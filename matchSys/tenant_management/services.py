"""Platform operations use dedicated connections, never change business routing."""
import copy
import hashlib
import json
import logging
import re
from contextlib import contextmanager

from django.db import DatabaseError, connections
from django.db.backends.mysql.base import DatabaseWrapper

PREFIX = 'matchsys_'
LEGACY_PREFIX = 'matchsys_tenant_'
MARKER = 'tenant_profile'
logger = logging.getLogger(__name__)


def database_error_hint(exc):
    code = exc.args[0] if exc.args and isinstance(exc.args[0], int) else None
    hints = {
        1044: '数据库账号无权访问源库或目标库',
        1045: '数据库账号认证失败',
        1050: '目标表已存在',
        1054: '表字段与预期不一致',
        1062: '复制数据存在唯一键冲突',
        1142: '数据库账号缺少当前操作权限',
        1146: '所需数据表不存在',
        1227: '复制数据库对象所需权限不足，请检查 DEFINER 及相关授权',
        1356: '视图引用或访问权限无效',
        2006: '数据库连接已断开',
        2013: '数据库操作期间连接中断',
    }
    detail = hints.get(code, '请查看 web 服务日志中的原始数据库异常')
    return f'MySQL {code}：{detail}' if code else detail


class TenantDisabled(ValueError):
    pass


def _has_enabled_column(cursor, name):
    cursor.execute('SELECT 1 FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND COLUMN_NAME=%s', [name, MARKER, 'enabled'])
    return bool(cursor.fetchone())


def tenant_enabled(name):
    with database(name) as db, db.cursor() as cursor:
        if not _has_enabled_column(cursor, name):
            return True
        cursor.execute(f'SELECT enabled FROM {quote(MARKER)} WHERE id=1')
        row = cursor.fetchone()
        return bool(row and row[0])


def require_enabled(name):
    if not tenant_enabled(name):
        raise TenantDisabled('该租户已停用，请联系平台管理员')


def set_enabled(domain, enabled):
    name = managed_schema(domain)
    with database(name) as db, db.cursor() as cursor:
        if not _has_enabled_column(cursor, name):
            cursor.execute(f'ALTER TABLE {quote(MARKER)} ADD COLUMN enabled BOOLEAN NOT NULL DEFAULT TRUE')
        cursor.execute(f'UPDATE {quote(MARKER)} SET enabled=%s WHERE id=1', [bool(enabled)])
        if not enabled:
            # Existing logins must not become valid again after re-enabling.
            cursor.execute('DELETE FROM django_session')


def normalize_domain(value):
    try:
        domain = value.strip().lower().encode('idna').decode('ascii')
    except UnicodeError:
        raise ValueError('请输入有效的邮箱域名')
    if len(domain) > 253 or '.' not in domain or any(
        not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
        for label in domain.split('.')
    ):
        raise ValueError('请输入有效的邮箱域名，例如 company.com')
    return domain


def tenant_label(domain):
    # Routing uses the company label; suffixes such as .com and .co.jp
    # intentionally identify the same tenant. Account lookup still uses full email.
    return normalize_domain(domain).split('.', 1)[0]


def schema_name(domain):
    name = PREFIX + tenant_label(domain)
    if len(name) > 64:
        raise ValueError('邮箱域名过长，生成的 Schema 名称不能超过 64 个字符')
    return name


def quote(value):
    return '`' + value.replace('`', '``') + '`'


@contextmanager
def database(name=None):
    config = copy.deepcopy(connections['default'].settings_dict)
    if name is not None:
        config['NAME'] = name
    db = DatabaseWrapper(config, alias='platform_operation')
    try:
        yield db
    finally:
        db.close()


def list_tenants():
    result = []
    with database() as db, db.cursor() as cursor:
        cursor.execute('SHOW DATABASES')
        names = [row[0] for row in cursor.fetchall()]
        for name in names:
            if not name.startswith(PREFIX):
                continue
            cursor.execute('SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s', [name, MARKER])
            if not cursor.fetchone():
                continue
            cursor.execute(f'SELECT company_name, email_domain FROM {quote(name)}.{quote(MARKER)} WHERE id=1')
            row = cursor.fetchone()
            if row:
                result.append({'company_name': row[0], 'email_domain': row[1], 'managed': True,
                               'enabled': tenant_enabled(name)})
        # Existing installation remains visible without changing its data.
        cursor.execute("SELECT settings FROM sys_settings WHERE name='company-info' AND deleted_at IS NULL LIMIT 1")
        row = cursor.fetchone()
        if row:
            info = json.loads(row[0]) if isinstance(row[0], str) else row[0]
            email = str(info.get('mail') or '')
            result.insert(0, {'company_name': info.get('company_name') or '现有公司',
                             'email_domain': email.rsplit('@', 1)[1] if '@' in email else '未配置',
                             'managed': False})
        elif source_name := connections['default'].settings_dict['NAME']:
            result.insert(0, {'company_name': source_name, 'email_domain': '未配置', 'managed': False})
    return result


def validate_password(password):
    if not password or len(password) > 255:
        raise ValueError('管理员密码不能为空，且不能超过 255 个字符')


def validate_tenant(company_name, domain):
    company_name = company_name.strip()
    if not company_name or len(company_name) > 100:
        raise ValueError('公司名不能为空，且不能超过 100 个字符')
    domain = normalize_domain(domain)
    return company_name, domain, schema_name(domain)


def create_schema(cursor, name):
    # Existing schemas must never be reused or overwritten.
    cursor.execute(f'CREATE DATABASE {quote(name)} CHARACTER SET utf8mb4')


def create_tenant(company_name, domain, password):
    company_name, domain, name = validate_tenant(company_name, domain)
    validate_password(password)
    if len('admin@' + domain) > 100:
        raise ValueError('管理员邮箱超过现有账号字段长度限制')
    if any(item['managed'] and tenant_label(item['email_domain']) == tenant_label(domain) for item in list_tenants()):
        raise ValueError('该公司域名标识已经属于一个租户（域名后缀不区分）')
    source = connections['default'].settings_dict['NAME']
    with database() as db, db.cursor() as cursor:
        # No IF NOT EXISTS: a concurrent create must fail rather than overwrite.
        create_schema(cursor, name)
    try:
        with database(name) as db, db.cursor() as cursor:
            copy_table_structure(cursor, source, name)
            # Only reusable navigation is copied; no customer business data.
            cursor.execute(f'INSERT INTO sys_menu SELECT * FROM {quote(source)}.sys_menu WHERE deleted_at IS NULL')
            cursor.execute("INSERT INTO sys_role (id, role_name, description, menu_list, created_at, updated_at) VALUES (999, '管理员', '公司管理员', '*', NOW(), NOW())")
            cursor.execute("INSERT INTO employee (id, name, email, department_name, position_name, status, created_by, updated_by, created_at, updated_at) VALUES (1, '公司管理员', %s, '系统管理', '管理员', 1, 1, 1, NOW(), NOW())", ['admin@' + domain])
            # MatchSys currently compares company passwords directly.
            cursor.execute("INSERT INTO user_login (employee_id, employee_name, user_name, password, role_id, menu_list, created_at, updated_at) VALUES (1, '公司管理员', %s, %s, 999, '[\"*\"]', NOW(), NOW())", ['admin@' + domain, password])
            cursor.execute("INSERT INTO sys_settings (name, settings, created_at, updated_at) VALUES ('company-info', %s, NOW(), NOW())", [json.dumps({'company_name': company_name, 'mail': 'admin@' + domain})])
            cursor.execute(f'CREATE TABLE {quote(MARKER)} (id INT PRIMARY KEY, company_name VARCHAR(100) NOT NULL, email_domain VARCHAR(253) NOT NULL, admin_employee_id BIGINT NOT NULL, enabled BOOLEAN NOT NULL DEFAULT TRUE)')
            cursor.execute(f'INSERT INTO {quote(MARKER)} (id, company_name, email_domain, admin_employee_id) VALUES (1, %s, %s, 1)', [company_name, domain])
    except Exception:
        # Only the new schema created by this invocation is rolled back.
        with database() as db, db.cursor() as cursor:
            cursor.execute(f'DROP DATABASE {quote(name)}')
        raise


def managed_schema(domain):
    domain = normalize_domain(domain)
    name = schema_name(domain)
    # Existing tenants remain manageable under the previous naming convention.
    legacy_name = LEGACY_PREFIX + domain.replace('-', '_h').replace('.', '_d')
    with database() as db, db.cursor() as cursor:
        cursor.execute('SHOW DATABASES')
        names = {row[0] for row in cursor.fetchall()}
    if name not in names and legacy_name in names:
        name = legacy_name
    if name == connections['default'].settings_dict['NAME']:
        raise ValueError('不能从租户管理页面操作当前业务数据库')
    with database(name) as db, db.cursor() as cursor:
        cursor.execute(f'SELECT email_domain FROM {quote(MARKER)} WHERE id=1')
        row = cursor.fetchone()
        if not row or tenant_label(row[0]) != tenant_label(domain):
            raise ValueError('租户信息不匹配')
    return name


def update_password(domain, password):
    validate_password(password)
    name = managed_schema(domain)
    with database(name) as db, db.cursor() as cursor:
        cursor.execute(f'SELECT employee_id FROM user_login WHERE employee_id=(SELECT admin_employee_id FROM {quote(MARKER)} WHERE id=1) AND deleted_at IS NULL')
        if not cursor.fetchone():
            raise ValueError('未找到租户管理员')
        cursor.execute(f'UPDATE user_login SET password=%s, password_expires_at=NULL, updated_at=NOW() WHERE employee_id=(SELECT admin_employee_id FROM {quote(MARKER)} WHERE id=1) AND deleted_at IS NULL', [password])


def delete_tenant(domain):
    name = managed_schema(domain)
    with database() as db, db.cursor() as cursor:
        cursor.execute(f'DROP DATABASE {quote(name)}')


def copy_table_structure(cursor, source, target):
    cursor.execute('SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s AND TABLE_TYPE=%s', [source, 'BASE TABLE'])
    tables = [row[0] for row in cursor.fetchall() if row[0] != MARKER]
    cursor.execute('SET FOREIGN_KEY_CHECKS=0')
    try:
        for table in tables:
            cursor.execute(f'SHOW CREATE TABLE {quote(source)}.{quote(table)}')
            ddl = cursor.fetchone()[1].replace(f'{quote(source)}.', f'{quote(target)}.')
            ddl = re.sub(r' AUTO_INCREMENT=\d+', '', ddl)
            cursor.execute(ddl)
    finally:
        cursor.execute('SET FOREIGN_KEY_CHECKS=1')
    return tables


def existing_admins():
    with database() as db, db.cursor() as cursor:
        cursor.execute("SELECT DISTINCT u.employee_id, u.employee_name, u.user_name FROM user_login u INNER JOIN employee e ON e.id=u.employee_id WHERE u.deleted_at IS NULL AND e.deleted_at IS NULL AND u.role_id=999 ORDER BY u.employee_id")
        return [{'id': row[0], 'name': row[1], 'account': row[2]} for row in cursor.fetchall()]


def copied_target():
    source = connections['default'].settings_dict['NAME']
    with database() as db, db.cursor() as cursor:
        cursor.execute('SELECT TABLE_SCHEMA FROM information_schema.COLUMNS WHERE TABLE_NAME=%s AND COLUMN_NAME=%s', [MARKER, 'source_schema'])
        for (name,) in cursor.fetchall():
            if not name.startswith(PREFIX):
                continue
            cursor.execute(f'SELECT 1 FROM {quote(name)}.{quote(MARKER)} WHERE id=1 AND source_schema=%s', [source])
            if cursor.fetchone():
                return name
    return None


def import_tenant(company_name, domain, admin_employee_id):
    company_name, domain, target = validate_tenant(company_name, domain)
    source = connections['default'].settings_dict['NAME']
    try:
        admin_employee_id = int(admin_employee_id)
    except (TypeError, ValueError):
        raise ValueError('请选择现有管理员')
    with database() as source_db, source_db.cursor() as source_cursor:
        # The source-scoped lock also serializes imports into different domains.
        lock = 'tenant_import_' + hashlib.sha256(source.encode()).hexdigest()[:48]
        source_cursor.execute('SELECT GET_LOCK(%s, 0)', [lock])
        if source_cursor.fetchone()[0] != 1:
            raise ValueError('现有业务库正在接入，请勿重复操作')
        created = False
        stage = '校验接入信息'
        try:
            if copied_target():
                raise ValueError('现有业务库已完成接入')
            if any(item['managed'] and tenant_label(item['email_domain']) == tenant_label(domain) for item in list_tenants()):
                raise ValueError('该公司域名标识已经属于一个租户（域名后缀不区分）')
            admin = next((item for item in existing_admins() if item['id'] == admin_employee_id), None)
            if admin is None:
                raise ValueError('请选择有效的现有管理员')
            account = admin['account'] or ''
            if '@' not in account or not account.rsplit('@', 1)[0]:
                raise ValueError('所选管理员账号必须为完整邮箱，请先调整原账号')
            if normalize_domain(account.rsplit('@', 1)[1]) != domain:
                raise ValueError('邮箱域名必须与所选管理员账号的完整邮箱域名一致')
            stage = '创建目标数据库'
            create_schema(source_cursor, target)
            created = True
            with database(target) as db, db.cursor() as cursor:
                stage = '复制表结构'
                tables = copy_table_structure(cursor, source, target)
                cursor.execute('SET FOREIGN_KEY_CHECKS=0')
                try:
                    for table in tables:
                        if table == 'django_session':
                            continue
                        stage = f'复制表数据（{table}）'
                        cursor.execute(f'INSERT INTO {quote(table)} SELECT * FROM {quote(source)}.{quote(table)}')
                finally:
                    cursor.execute('SET FOREIGN_KEY_CHECKS=1')
                stage = '复制存储过程及函数'
                # Routines precede views; triggers follow inserts to avoid firing on copied rows.
                cursor.execute('SELECT ROUTINE_NAME, ROUTINE_TYPE FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=%s', [source])
                routines = cursor.fetchall()
                for routine, kind in routines:
                    cursor.execute(f'SHOW CREATE {kind} {quote(source)}.{quote(routine)}')
                    ddl = cursor.fetchone()[2]
                    cursor.execute(ddl.replace(f'{quote(source)}.', f'{quote(target)}.'))
                stage = '复制视图'
                cursor.execute('SELECT TABLE_NAME FROM information_schema.VIEWS WHERE TABLE_SCHEMA=%s', [source])
                pending = [row[0] for row in cursor.fetchall()]
                while pending:
                    remaining = []
                    last_error = None
                    for view in pending:
                        cursor.execute(f'SHOW CREATE VIEW {quote(source)}.{quote(view)}')
                        ddl = cursor.fetchone()[1].replace(f'{quote(source)}.', f'{quote(target)}.')
                        try:
                            cursor.execute(ddl)
                        except DatabaseError as exc:
                            last_error = exc
                            remaining.append(view)
                    if len(remaining) == len(pending):
                        raise last_error
                    pending = remaining
                stage = '复制触发器'
                cursor.execute('SELECT TRIGGER_NAME FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=%s', [source])
                triggers = cursor.fetchall()
                for (trigger,) in triggers:
                    cursor.execute(f'SHOW CREATE TRIGGER {quote(source)}.{quote(trigger)}')
                    ddl = cursor.fetchone()[2]
                    cursor.execute(ddl.replace(f'{quote(source)}.', f'{quote(target)}.'))
                stage = '登记并启用租户'
                cursor.execute(f'CREATE TABLE {quote(MARKER)} (id INT PRIMARY KEY, company_name VARCHAR(100) NOT NULL, email_domain VARCHAR(253) NOT NULL, admin_employee_id BIGINT NOT NULL, enabled BOOLEAN NOT NULL DEFAULT TRUE, source_schema VARCHAR(64) NOT NULL)')
                cursor.execute(f'INSERT INTO {quote(MARKER)} (id, company_name, email_domain, admin_employee_id, source_schema) VALUES (1, %s, %s, %s, %s)', [company_name, domain, admin_employee_id, source])
        except Exception as exc:
            logger.exception('Tenant import failed: source=%s target=%s stage=%s', source, target, stage)
            cleanup_failed = False
            if created:
                try:
                    source_cursor.execute(f'DROP DATABASE {quote(target)}')
                except DatabaseError:
                    cleanup_failed = True
                    logger.exception('Unable to remove incomplete tenant schema: %s', target)
            if isinstance(exc, DatabaseError):
                cleanup = '；目标库清理失败，请运维确认后再重试' if cleanup_failed else ''
                raise ValueError(f'接入失败：{stage}。{database_error_hint(exc)}{cleanup}') from exc
            if cleanup_failed:
                raise ValueError('接入失败且目标库清理失败，请运维查看日志并清理后再重试') from exc
            raise
        finally:
            try:
                source_cursor.execute('SELECT RELEASE_LOCK(%s)', [lock])
            except DatabaseError:
                logger.exception('Unable to release tenant import lock: %s', lock)
    return target
