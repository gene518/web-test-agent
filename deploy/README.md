# 单机 VPS H5 部署

本目录提供“不使用 Nginx、单台 VPS、Docker Compose”的私有化方案。Caddy 是唯一公开服务，监听 `8080` 并提供 H5 静态文件和两个同源代理：

- `/api/langgraph/*` -> `agent:2024`
- `/api/artifacts/*` -> Agent 的只读产物预览与下载路由

正常运行时只有三个常驻容器和两个镜像：

| 分组 | 容器 | 镜像与职责 |
| --- | --- | --- |
| 核心运行组 | `agent`、`scheduler` | 共用 Agent 镜像；分别运行 LangGraph 服务和定时调度进程 |
| 访问入口组 | `web` | 使用 Web 镜像；提供 H5 和反向代理 |

该方案没有 Updater 容器、Docker socket、浏览器内版本检查或自动重启流程。版本升级由部署人员明确更新源码后重新构建，避免把宿主机 Docker 控制权交给 Web 可达服务。

## H5 网络边界

H5 可以启动 Agent、消耗模型额度并查看测试产物，因此 Web 入口强制 HTTP Basic Auth 登录：除 `/health` 和 `/health/agent` 两个健康检查外，H5 页面、`/api/langgraph/*` 和 `/api/artifacts/*` 未登录一律返回 401，浏览器弹出原生登录框。账号 `H5_BASIC_AUTH_USER` 和 bcrypt 哈希 `H5_BASIC_AUTH_HASH` 必填，只注入 Web 容器；缺失、明文或未转义时 `start-container.sh` 拒绝启动。登录对整个浏览器会话生效，没有退出按钮，关闭浏览器即退出。默认 `H5_BIND_ADDRESS=127.0.0.1`，仅允许部署主机本机访问。

Basic Auth 只做单账号入口校验，没有失败次数限制和用户隔离；凭据随每个请求发送，经 HTTP 访问时为明文传输。

浏览器会缓存登录凭据，并可能在其他网站发起的请求中自动附带。LangGraph 默认对任意来源回写允许跨域且允许凭据的响应头，因此 Caddy 在受保护路由中删除全部 `Access-Control-*` 响应头，并对 `Sec-Fetch-Site` 为 `cross-site` 或 `same-site` 的请求返回 403，只放行 GET/HEAD 的顶层页面跳转（例如从聊天工具点开 H5 链接）。H5 同源访问和桌面端直连本机后端均不受影响；命令行等不带 `Sec-Fetch-Site` 的客户端按普通登录校验处理。

每个错误密码都会触发一次 bcrypt 比对（默认 cost 14，约 1 核秒），Compose 为 Web 容器设置 `cpus: "1.0"`，被反复猜密码时只拖慢入口，不抢占 Agent 与 Scheduler 的 CPU。公网实例如需进一步防护，可在宿主机或云防火墙按来源 IP 限流。需要从其他设备访问时，可将 `H5_BIND_ADDRESS` 改为 `0.0.0.0`，但只能部署在 VPS 防火墙白名单、可信 VPN 或其他受控网络中；暴露到不可信公网前必须在外层提供 HTTPS，并使用足够强的密码。

Artifact HTTP 接口只读，并将目标约束到 `/data/projects` 的真实路径；目录穿越、符号链接逃逸、隐藏目录、`node_modules`、认证状态和常见密钥文件均返回 404。HTML、SVG 等主动内容不会直接以内联原始响应执行。每次预览、下载和图片请求都会在 Agent 容器日志中记录 `【产物@@预览】`、`【产物@@下载】` 或 `【产物@@图片】`（相对路径、状态码和耗时，不含文件内容），被拒绝的请求记为 WARNING，可用 `bash start/container/start-container.sh logs agent` 排查。

### 腾讯云域名入口

2026-09-06，按部署所有者明确要求，`https://tencent.geneecho.top` 向所有 IPv4 来源开放。2026-12-02 起该实例启用上述 Basic Auth 登录，账号为 `admin`；明文密码按部署所有者要求单独备份在服务器 `/home/ubuntu/web-test-agent-登录信息.txt`（属主 `ubuntu`，权限 `0600`，位于源码目录之外，拉取代码和重新构建不会改动），忘记密码时 SSH 登录服务器查看。登录后所有用户共用同一账号、模型额度、对话与产物，不提供用户隔离；HTTPS 由宿主机 Caddy 提供，保护登录凭据的传输。

修改密码时：在服务器生成新哈希写入 `deploy/.env` 的 `H5_BASIC_AUTH_HASH`，同步更新上述明文备份文件，再执行 `bash start/container/start-container.sh up` 重建 Web 容器。该明文备份文件应与 `deploy/.env` 一同纳入服务器备份。

服务器源码位于 `/home/ubuntu/web-test-agent`。三个业务容器保持不变；宿主机另运行 Ubuntu 软件源安装的 `caddy.service`，代理到 `127.0.0.1:8080`。远端 `deploy/.env` 使用 `H5_BIND_ADDRESS=127.0.0.1`、`H5_PORT=8080`。腾讯云防火墙对全部 IPv4 放行 TCP 80/443，不放行 8080；80 自动跳转 HTTPS。无需 SSH 隧道，访问地址不带端口。

宿主机 `/etc/caddy/Caddyfile` 内容如下（与容器内的 `deploy/Caddyfile` 职责不同）：

```caddyfile
{
    admin 127.0.0.1:2019
}

tencent.geneecho.top {
    encode zstd gzip
    header Strict-Transport-Security "max-age=31536000"
    reverse_proxy 127.0.0.1:8080 {
        flush_interval -1
    }
}
```

Caddy 自动申请并续期证书，证书和 ACME 状态持久化到 `/var/lib/caddy/.local/share/caddy`；应与 `/etc/caddy/Caddyfile` 一同备份，保持域名解析及 80/443 可达。该 systemd 服务独立于 Compose，日常检查和重载：

```bash
sudo caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
sudo systemctl status caddy --no-pager
sudo journalctl -u caddy -n 50 --no-pager
curl -fsS https://tencent.geneecho.top/health
# 未登录应返回 401；带账号访问时 curl 会提示输入密码。
curl -s -o /dev/null -w '%{http_code}\n' https://tencent.geneecho.top/api/langgraph/info
curl -fsS -u admin https://tencent.geneecho.top/api/langgraph/info
```

2026-09-06，Master 和 Specialist 均切换为 `gpt-5.6-terra`，已从运行容器验证真实模型响应、JSON 输出和工具调用续接。该记录仅表示当时容器的验证结果；当前源码配置以 `web-agent/.env` 为准，配置变更需要重新部署后验证。模型凭据仅保留在 `web-agent/.env` 与 Agent 容器环境中，不在文档中记录。

## 首次启动

要求 Docker Engine 和 Compose v2，宿主机 CPU 为 x86_64。Agent 使用 `linux/amd64`，Playwright 与 MCP 固定为 `1.61.1`，容器内以非 root `pwuser` 运行。

```bash
# 在仓库根目录执行。`web-agent/.env` 包含模型凭据，两份部署配置均只允许当前部署用户读取。
umask 077
cp web-agent/.env.example web-agent/.env
cp deploy/.env.example deploy/.env
chmod 600 web-agent/.env deploy/.env
cd deploy

# UID/GID 1001 是 Agent 镜像内 pwuser 的数字身份。
sudo install -d -o 1001 -g 1001 -m 0750 data data/projects data/config
sudo install -o 1001 -g 1001 -m 0640 \
  ../web-agent/scheduler_tasks.example.json data/config/scheduler_tasks.json

# 输出需要写入 deploy/.env 的两个宿主机绝对路径。
deploy_dir="$(pwd -P)"
echo "PROJECTS_HOST_PATH=$deploy_dir/data/projects"
echo "CONFIG_HOST_PATH=$deploy_dir/data/config"

# 生成 H5 登录密码哈希，输出已把每个 $ 转义成 $$，整行写入 deploy/.env 的 H5_BASIC_AUTH_HASH。
docker run --rm caddy:2.10.2-alpine caddy hash-password --plaintext '替换为密码' | sed 's/\$/$$/g'
```

模型连接与 LangSmith/Langfuse 观测配置只在 `web-agent/.env` 中维护。Master 和 Specialist 各自保留完整的 family、channel、model、API key、base URL 和 thinking 字段；两者可以使用同一服务和密钥。`LANGSMITH_TRACING` 不再由 Compose 固定关闭；`LANGFUSE_ENABLED=true` 时，Compose 仅把 Langfuse 凭据传给 Agent 容器，Scheduler 仍通过 LangGraph API 执行独立图，无需持有观测密钥。

修改模型或观测配置后，在仓库根目录执行 `bash start/container/start-container.sh up`，Compose 会重新创建配置变化的 Agent 容器并等待健康检查；直接执行 `docker compose restart` 不会重新读取环境变量。同步维护脱敏的 `web-agent/.env.example`，并核对新容器实际加载的模型名、Langfuse 初始化日志和真实模型响应。Cloud 端的 trace 需要在填入项目密钥后再核验。

`deploy/.env` 只需要配置：

- `H5_BIND_ADDRESS`、`H5_PORT`：H5 的宿主机监听地址和端口。
- `H5_BASIC_AUTH_USER`、`H5_BASIC_AUTH_HASH`：H5 登录账号和转义后的 bcrypt 密码哈希，必填；不要在 `deploy/.env` 中保存明文密码。
- `PROJECTS_HOST_PATH`：测试工程、脚本和报告的宿主机绝对路径。
- `CONFIG_HOST_PATH`：Scheduler 配置的宿主机绝对路径。

Compose 只把模型连接和观测凭据传入 Agent；Scheduler 获得运行所需的非密钥配置，并通过内部地址 `http://agent:2024` 创建监控对话。两份配置文件仅用于 Compose 插值，不作为广域 `env_file` 注入。

两份 `.env` 必须保持 `0600`。`PROJECTS_HOST_PATH` 必须允许 UID 1001 读写，`CONFIG_HOST_PATH` 由 Agent 读写、Scheduler 只读挂载；否则生成脚本、报告或定时配置会失败。

随后回到仓库根目录启动：

```bash
cd ..
bash start/container/start-container.sh bootstrap
bash start/container/start-container.sh status
```

## 运行、升级与持久化

- `web-test-agent-langgraph-state` 保存 checkpoint、线程和 store。
- `PROJECTS_HOST_PATH` 保存测试工程、Playwright 脚本及分析报告。
- `CONFIG_HOST_PATH/scheduler_tasks.json` 由 Agent 写入、Scheduler 读取。
- Agent 与 Scheduler 共用项目目录和同一版本的 Agent 镜像。

版本升级由部署人员在维护窗口中执行：

```bash
git pull --ff-only origin main
bash start/container/start-container.sh bootstrap
```

`bootstrap` 会从当前检出的源码重新构建镜像并等待三个服务健康。从未启用 H5 登录的旧版本升级时，先按“首次启动”生成密码哈希，把 `H5_BASIC_AUTH_USER`、`H5_BASIC_AUTH_HASH` 写入 `deploy/.env`，否则启动脚本会拒绝启动。CI 仍为 `main` 的 Agent/Web 发布镜像生成不可变 digest 和 cosign 签名，但本地启动不自动拉取或安装任何远程版本。

常用运维命令：

```bash
bash start/container/start-container.sh logs
bash start/container/start-container.sh logs agent scheduler
bash start/container/start-container.sh status
bash start/container/start-container.sh down
```

删除 named volume 会丢失会话状态，启动脚本不提供该破坏性操作。备份时至少保存 `web-test-agent-langgraph-state`、`deploy/data/`、`web-agent/.env` 和 `deploy/.env`。
