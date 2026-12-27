# 影刀迁移助手 · 授权版

## 本机运行

1. 在项目目录双击 run_license.bat，保持授权服务运行。已运行时直接访问 http://127.0.0.1:8171/ 。
2. 打开当前 Windows 用户目录下的 .yd-license 文件夹。访问 http://127.0.0.1:8171/admin ，用记事本打开 admin 文件，复制管理员令牌登录。未配置 YD_TOTP 时验证码留空。管理员会话一小时有效，刷新页面后需要重新登录。不要发送管理员令牌、private 文件、数据库或项目源码给客户。在中枢迁移模式下，要在账号的「管理」中或在授权版客户端的「账号管理」中添加接收人账号并设置服务器端影刀密码；密码只保存在服务器的 Windows 凭据管理器。
3. /tools 注册并下载，使用账号密码登录桌面端。个人注册赠 1 次，企业注册赠 10 次。邀请方获得与新用户相同的次数，奖励不叠加。登录 /account 可查看明细、邀请和转让机会。企业信息为用户自填，未进行工商认证。每台设备限一个免费账号。
4. 恩零生产环境以 README 中的桌面端执行说明为准。下述 Windows 中枢模式仅用于独立部署。
5. run_web.bat 启动同一官网/中枢服务。开发版 CLI 和源码仍可独立运行，不受 EXE 授权限制。只给用户分发正式服编译的 EXE。客户端构建时的 YD_SERVER 决定连接哪个服务器；当前本机调试版连接 127.0.0.1:8171，跨机使用需在构建时指向服务器的 HTTPS 地址。

## 中枢迁移（Windows）

当前服务器端迁移要求 Windows 主机，并安装影刀桌面客户端：

- 服务器使用 Windows 凭据管理器保存接收人影刀密码；客户端不保存目标密码。
- 管理员可在 /admin 的账号「管理」中，授权版客户端也可在「账号管理」中，为当前账号添加、编辑接收人并设置服务器端影刀密码。密码只发送到服务器，不保存在客户端；服务器会提示哪些接收人未配置密码。
- 客户端在「迁移前检查」生成本机归档并登记服务器计划；确认后才上传归档。服务器解包、校验、重签签名临时副本、登录目标账号、上传、创建和回查，整个过程在请求结束后清理临时文件，不长期保存应用源码。
- `/yingdao-to-python.zip` 由官网提供下载；授权版客户端界面不再显示下载按钮。
- 中枢端目前直接执行迁移；Worker 集群调度尚未实现。Linux Docker 部署只用于授权官网、客户端和 Skill 下载，不执行中枢迁移。

## 行为与限制

- 首次激活计时从服务端接受首个设备开始，所有设备共用到期时间。按天计算，每天 24 小时。也可生成时开始、指定日期或永久。永久授权仍需联网验证。固定日期按管理员浏览器本地时间输入，服务端按时间戳计算。
- 首次和再次启动必须在线。运行中约每 10 分钟复查，提交迁移前主动复查。遇到网络中断仅在上次成功验证后 30 分钟内且未到期时继续；服务端明确拒绝立即失效。禁用后新任务和批次内尚未授权的目标不再执行，已开始的单账号上传/创建不会被强制回滚。解绑后旧凭证失效，用户可用账号密码重新登录。如需收回使用权，请禁用账号。
- 授权验证请求只带设备标识摘要、软件版本、随机请求编号和账号密码或设备令牌；客户端只把设备令牌保存在本机 Windows 凭据管理器。授权版客户端的账号管理会把接收人账号和影刀密码提交到服务器，密码只写入服务器的 Windows 凭据管理器，不在本机保存。中枢迁移开启后，用户确认提交时客户端会把应用归档、应用名称/UUID、目标账号名、摘要和计划令牌上传到服务器；服务器在请求期间临时处理归档，并登录目标账号创建个人副本。服务器计划和迁移事件保留名称、目标、摘要等元数据，不持久化应用归档。服务器管理员必须保护服务器、管理令牌和 Windows 账户。设备编号来自 Windows 安装标识的摘要，重装系统可能需要解绑；它不是硬件级防复制保证。
- 签名私钥只在授权服务端。客户端校验响应签名、设备及本次请求编号。服务器记录账号信息、激活与验证时间、设备、管理操作。定期备份数据库与密钥，按业务需要清理日志。仅向可信管理员授予管理权限。
- 测试用 SQLite 数据与生产 PostgreSQL 数据独立。本机管理员令牌不能在新生产服务上使用。

## 生产部署

> 服务器端迁移需要 Windows 中枢（影刀运行时 + Windows 凭据管理器）。下面的 Linux Docker 说明用于授权官网、客户端下载和 Skill 下载；当前容器内不会执行中枢迁移，也不应把 Linux 容器配置为迁移执行器。Worker 集群调度尚未实现。

将项目根目录（至少包含 license_server 和 sb_migrate）复制到装有 Docker Compose 的 Linux 主机，然后进入 license_server 目录操作。设置 DNS 指向该主机，仅开放反向代理需要的 80/443 端口。配置入口限流，管理路径 /admin、/login、/manage 建议限制到管理员网络。公开 /、/download、/trial/register、/trial/login 和 /verify。不要发布内部服务端口。参考 [OWASP REST 安全指南](https://cheatsheetseries.owasp.org/cheatsheets/REST_Security_Cheat_Sheet.html)。

在 license_server 目录创建 .env，填实际域名和独立生成的随机十六进制数据库密码。可选 YD_TOTP 为验证器应用使用的 Base32 密钥，管理员通过安全渠道预先配置。限制文件权限。

    DOMAIN=license.example.com
    DB_PASS=用随机生成的64位十六进制值替换
    YD_TOTP=

首次执行以下命令，init 只执行一次。

    docker compose build
    docker compose run --rm --no-deps server python -m license_server.server init
    docker compose up -d
    docker compose exec server cat /data/admin
    docker compose cp server:/data/public ./public

请在个人安全终端读取管理员令牌。访问 https://实际域名/admin 验证管理员登录。保留 keys、pg、cert 数据卷，勿执行 down -v。使用单个服务实例。将 public 公钥文件复制到 Windows 打包机，不复制私钥。

## Windows 重新构建

本项目当前已经创建 .buildenv。全新 Windows 打包环境可从项目根目录执行以下命令。

    python -m pip install uv
    python -m uv venv --python 3.13 .buildenv
    python -m uv pip install --python .buildenv\Scripts\python.exe -r desktop/requirements.txt

在 PowerShell 中指定正式域名与公钥绝对路径，关闭旧版 EXE 后打包。

    $env:YD_SERVER = 'https://license.example.com'
    $env:YD_PUBLIC = 'D:\keys\public'
    .\build.bat

生成 dist/影刀迁移助手.exe。把正式版复制到服务器的 license_server/downloads/assistant.exe，替换文件后通过 /download 核对下载内容。同时把 dist/yingdao-to-python.zip 复制到 license_server/downloads/yingdao-to-python.zip（Docker Compose 会用 YD_SKILL 指向它）。容器只读挂载 downloads 文件夹。缺少安装包时下载接口返回 503。务必在另一台测试电脑验证激活、重启、禁用和更新，验证真实业务后再发行。后续更新保持授权域名和公钥不变。

如需在全新电脑搭建本机调试服务，安装 Python 3.13 或更高版本并运行以下命令，再使用该机生成的公钥重新打包。

    python -m pip install -r license_server/requirements.txt
    python -m license_server.server init
    python -m license_server.server

单元测试另需 httpx。运行 python -m unittest test_license 。测试使用临时数据库。

## 恩零轻量执行器

在 enling 仓库运行 `python -m scripts.build_lite --out ../sb-to-c/license_server/downloads`。将生成的 enling-lite.zip 单独复制到服务器 license_server/downloads 下。该目录不进 Git，compose.nling.yaml 已将其只读挂载到 /downloads。更新官网服务后，企业账户可在「账户中心 → 应用中心」下载。非容器部署可设置 NLING_EXECUTOR_FILE 为发行包绝对路径。不要把 .env 或签名私钥放进下载目录。

登录企业账户后核对 /account/executor/info 中的 SHA-256 与本地 Get-FileHash 结果，下载地址为 /account/executor。客户端只连接已升级的企业调度中心。官网提供执行器和授权安装包，企业管理员仍通过企业库下发版本。桌面版由企业网关下发签名升级包。命令行版首次升级、替换启动器或变更 Python 依赖时仍须手动安装。

### Windows 离线发行包

将 Enling-Setup.exe 发布到 license_server/downloads/。默认优先提供该文件，不存在时回退到 enling-lite.zip。显式设置 NLING_EXECUTOR_FILE 时始终使用指定文件，若以前配置了 ZIP 绝对路径，请改为 EXE 路径或移除该设置。企业用户仍通过 /account/executor 下载，/account/executor/info 返回 installer 标记、大小和 SHA-256。部署时应先完成 Windows 发行签名，再在服务器下载目录原子替换文件。EXE 不用于网关自动升级。

## 企业调度中心下载

将 Enling-Server-Setup.exe 单独发布到官网只读下载目录，或配置 NLING_SERVER_FILE 指向该文件。企业账号通过 /account/server/info 获取文件大小和 SHA-256，通过 /account/server 下载。上线前检查未登录请求被拒绝，容器内文件哈希应与发布机一致。现版本未签名，签名后需同步修改账户页上的签名提示。执行器包单独管理。
