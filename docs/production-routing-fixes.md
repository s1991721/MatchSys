# 生产登录及面试链接修复

`/matchSys/tenant-management/login/` 原先命中静态目录并回退到公司 `login.html`，
相对 CSS/JS 路径也因此错误。Nginx 现在将这个入口以 308 跳转至
`/tenant-management/login/`，并将整个 `/tenant-management/` 代理到 Django。
登录表单、后续跳转和平台 Cookie 都使用 Django 原生路径。
MatchSys 通过 `SECURE_PROXY_SSL_HEADER` 读取 Nginx 覆盖的
`X-Forwarded-Proto`，使 HTTPS 表单提交通过同源 CSRF 校验。

AI 面试部署未设置 `AI_INTERVIEW_DEBUG`，默认开发模式生成了 localhost 邀请。
Compose 现在显式设置 `AI_INTERVIEW_DEBUG=false`，以及
`AI_INTERVIEW_INVITATION_BASE_URL=https://aomera.co.jp/ai_interview/candidate.html`。
可通过部署环境中的同名变量覆盖候选人页面地址。

## 发布

更新服务器使用的 `docs/start/docker-compose.yml`，并发布包含当前代码的
MatchSys web 和 Nginx 新镜像，在 Compose 中更新对应镜像版本。
Nginx 配置打包在镜像中，只重启旧镜像不会应用此次路由修改。
AI 面试服务需要重新创建容器才能读取新增环境变量。

在服务器上执行（使用服务器实际 Compose 文件路径）：

```sh
docker compose -f docs/start/docker-compose.yml pull web nginx
docker compose -f docs/start/docker-compose.yml up -d --force-recreate web ai_interview nginx
docker compose -f docs/start/docker-compose.yml exec nginx nginx -t
```

确认部署环境没有将 `AI_INTERVIEW_INVITATION_BASE_URL` 覆盖成 localhost。
重新创建面试或重新生成邀请，确认地址为
`https://aomera.co.jp/ai_interview/candidate.html?code=...`。
已复制或发送的 localhost 链接不会自动变更，可保留原 code 并替换页面地址。
访问原租户管理入口，确认进入平台管理员登录页，登录后进入租户列表。

## 本地验证

```sh
ENABLE_SCHEDULER=false .venv/bin/python matchSys/manage.py check
docker compose -f docs/start/docker-compose.yml config --quiet
```
