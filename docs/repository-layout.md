# 仓库目录与业务系统运行方式

顶层项目目录：academy、ai_interview、matchSys、docker_mysql_img、docs、nginx、website。

matchSys 包含 Django 项目配置 project、业务应用、ai 分类模型、frontend、upload、logs，以及业务 Dockerfile 和依赖文件。业务数据库历史脚本放在 matchSys/sql；数据库镜像初始化脚本仍位于 docker_mysql_img/init。

## 本地开发

从仓库根目录执行：

```sh
.venv/bin/python matchSys/manage.py runserver
ENABLE_SCHEDULER=false .venv/bin/python matchSys/manage.py check
```

虚拟环境保留在仓库根目录。IDE 工作目录建议设置为 matchSys，解释器仍使用根目录 .venv/bin/python。

## 镜像构建

所有以下命令均从仓库根目录执行，构建上下文为仓库根目录：

```sh
docker build -f matchSys/Dockerfile -t matchsys-web:local .
docker build -f nginx/Dockerfile -t matchsys-nginx:local .
docker build -f docker_mysql_img/Dockerfile -t matchsys-mysql:local .
```

业务镜像将 matchSys 内容复制到 /app，将 website 复制到 /app/website，WEBSITE_ROOT 指向该目录。本地 WEBSITE_ROOT 默认指向仓库根目录的 website。

业务容器工作目录仍为 /app，project.wsgi 入口、/app/upload 和 /app/logs 挂载位置保持一致。无需因目录调整重建数据库或删除数据卷。
