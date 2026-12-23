# 移动云电脑保活面板（统一二开版）

统一管理 **移动云电脑 公众版（ecloud）** 与 **政企版（V3.8.2）** 多账号的 Web 保活面板。

## 功能

- 公众版 / 政企版多账号统一管理，管理密码登录（签名 Cookie 会话）
- 多账号卡片：账号、状态、配置、上次保活时间、到期日期、保活间隔；
  点击卡片进入详情查看完整信息与操作，支持查看/刷新桌面、短信登录/重新登录、
  启停桌面保活、账号保活（公众版）、实时日志、修改配置、删除账号
- 支持拖拽卡片调整显示顺序（服务端持久化）
- 顶部统计：账号数、已登录、保活运行、**今日成功 / 今日失败**（当日保活次数，跨天自动归零）、公众版 / 政企版；点击「今日成功」或「今日失败」可分别查看对应账号、次数、最后时间与最近运行时长 / 失败原因
- 卡片/详情展示云电脑配置、地区、到期日期与剩余天数
- 详情展示移动云账号用户名（从云账号接口获取并缓存）
- 企业微信群机器人通知：
  - 账号登录态失效告警 / 恢复通知
  - 保活失败持续未恢复告警 / 恢复通知（自动重登恢复的瞬时失败不发送通知）
  - 云电脑到期提醒（可自定义提前天数与每日通知时间）
  - 通知总开关与 Webhook 在面板「通知与日志」中配置
- 日志自动清空：默认每 7 天清空一次全部账号日志，周期可自定义（1–365 天）
- 保活间隔支持按分钟设置（最小 1 分钟）
- 政企版登录态自动维护：token 临近有效期时提前主动刷新登录态，避免每 30 分钟因 token 过期产生一次失败记录；若仍遇到失效，则自动重新登录并立即重试保活作为兜底
- 政企版桌面自动恢复：检测到桌面关机/不可用或保活异常时自动查询桌面状态，必要时调用开机接口（`operate=available`）自动开机并轮询恢复（默认等待 300 秒，`ECLOUD_ENT_POWERON_TIMEOUT` 可调）；`desktopUptime` 返回空/`None`/无效值时按关机处理并触发自动开机；同时记录桌面运行时长重置（重启/关机再开机）情况
- 政企版 CMSSZTE 桌面 Path B 会话保活：对比官方客户端桌面连接流程，对 CMSSZTE 桌面使用真实 SPICE 桌面心跳 + 运行时长校验（`ent_pathb_worker.py` 独立子进程，按桌面 `customLoginParams` 自动选择区域 CAG，凭证/配置权限 600，按轮次自动签发/复用 connectStr）
- 政企版 ZTE 桌面真实会话保活：对 `originCompanyCode=ZTE` 的桌面自动启用 `zte_session` 模式（后续新添加的 ZTE 账号同样自动适配），由 `ent_zte_worker.py` 常驻子进程复刻官方客户端主会话链路：`customLoginParams` 发现 CAG/csapip → 明文 `connectStr` 签发 → TCP 178 字节 ZTEC 头 + 220 字节 auth（使用 `-p` 内层桌面端口）→ 同 socket TLS 1.3 → CAGMux 多路复用 → RAW SPICE 主链路 + 7 条子链路认证 → 21Hz 显示心跳与自动应答；面板每轮仍用 HTTP `desktopUptime` 校验运行时长/状态并负责关机自动开机，worker 异常会自动重启/重签；ZTE 协议模块收进 `vendor/zte/`（基于 MIT 开源的 1936-zero/cmcc-cloud-alive 纯 Python 实现并适配 173 实测参数）
- 公众版官方客户端会话对齐：登录/重登时保存 accessTicket；按官方客户端流程调用 `/login/recordDeviceInfo` 获取 loginUid 与上报周期（intervalTime），随后周期性调用 `/session/updateSessionStatus` 上报登录状态（loginStatus=0、connectList=[]）；会话状态单独保存在 `client_session.json`（权限 600），与 Path B 桌面保活、账号登录态保活并行，不覆盖 `cloud_pc.json`
- 公众版账号保活网络异常自动修复：单个检测接口断连不打断整轮；遇到瞬时断连/超时按 2、5、10 秒自动重试，重试恢复不进入失败告警状态（`ECLOUD_ACCOUNT_KEEPALIVE_RETRY_DELAYS` 可调）
- 白色主题，自适应布局

## 目录结构

- `panel.py`：统一面板（Flask），管理密码登录、通知设置、当日统计、`/api/p/*` 反向代理到公众版后端，`/api/e/*` 为面板内置的政企版多账号运行时（复用 `vendor/enterprise` 协议模块）。
- `vendor/public/`：上游 [1936-zero/ecloud-cmsszte-alive](https://github.com/1936-zero/ecloud-cmsszte-alive)（MIT），以独立 systemd 服务运行在 `127.0.0.1:18081`，由面板代理访问；已适配短信设备信任回退与多账号卡片。
- `vendor/enterprise/`：上游 [imHansiy/ecloud-cloudpc-keepalive](https://github.com/imHansiy/ecloud-cloudpc-keepalive)，面板进程内导入其 `login/desktop_list/desktop_session` 等模块实现多账号。
- `ent_pathb_worker.py`：政企版 CMSSZTE 桌面的 Path B SPICE 保活单轮子进程（隔离 `vendor/public` 与 `vendor/enterprise` 同名模块，输入经 0600 临时文件传递）。
- `ent_zte_worker.py` / `ent_zte_loop.py`：政企版 ZTE 桌面真实会话常驻 worker（CAG TLS 1.3 + CAGMux + RAW SPICE 主/子链路 + 21Hz 心跳）及面板守护循环（自动重启、日志与状态文件 0600）。
- `vendor/zte/`：ZTE CAG/RAW SPICE 纯 Python 协议实现（MIT，见 `vendor/zte/LICENSE`）。
- `templates/`、`static/`：统一单页前端。
- `deploy/`：systemd 服务单元。
- `desktop_app.py` / `packaging/windows.spec` / `packaging/README-win.txt`：Windows exe 版入口、PyInstaller 打包配置与使用说明。
- `packaging/scripts/`：Windows 启动/停止/重启/打开/状态/开机自启脚本（GBK bat + VBS 无窗口启动器），打包时平铺进 exe 目录。

## Windows 版（Win10/11 exe）

免安装 Python 的桌面运行版：解压后双击 `EcloudPanel.exe` 即可，功能与服务器版一致
（公众版 + 政企版多账号、Path B / ZTE 真实会话保活、通知、统计）。

- 发布包：GitHub Releases 的 `EcloudPanel-win64.zip`（或本地 `release/EcloudPanel-win64.zip`）
- 控制脚本（exe 同目录）：`启动面板.bat`（后台无窗口启动）、`停止面板.bat`、`重启面板.bat`、`打开面板.bat`、`查看状态.bat`、`开机自启-开.bat` / `开机自启-关.bat`（登录自启计划任务）
- 首次运行自动生成管理密码，保存在 exe 同级 `data\首次运行密码.txt`，浏览器自动打开 `http://127.0.0.1:8088`
- 公众版后端作为子进程自动随主程序启动（仅监听 127.0.0.1，内部随机令牌）；关闭控制台窗口即停止全部保活
- 账号数据/日志保存在 exe 同级 `data\`；端口占用时自动改用相邻端口
- 命令行重置密码：`EcloudPanel.exe set-password <新密码>`

自行构建（Windows x64，Python 3.8+）：

```bat
python -m venv .venv-win
.venv-win\Scripts\pip install flask==2.0.3 werkzeug==2.0.3 jinja2==3.0.3 requests pycryptodome pyinstaller==5.13.2
.venv-win\Scripts\pyinstaller packaging\windows.spec --noconfirm --distpath dist --workpath build-win
```

产物在 `dist\EcloudPanel\`（onedir，含 Python 运行时）。入口 `desktop_app.py`
也支持源码直接运行：`python desktop_app.py`。

## 部署（Linux 服务器）

以部署到 `/opt/ecloud-panel` 为例：

```bash
python3 -m venv /opt/ecloud-panel/.venv
/opt/ecloud-panel/.venv/bin/pip install -i https://mirrors.aliyun.com/pypi/simple/ flask requests pycryptodome

# 设置面板管理密码
/opt/ecloud-panel/.venv/bin/python /opt/ecloud-panel/panel.py set-password '<管理密码>'

# systemd
cp /opt/ecloud-panel/deploy/ecloud-public.service /etc/systemd/system/
cp /opt/ecloud-panel/deploy/ecloud-panel.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now ecloud-public ecloud-panel

# 防火墙放行面板端口
ufw allow 8088/tcp
```

`/opt/ecloud-panel/data/panel.env`：

```env
ECLOUD_PUBLIC_BASE=http://127.0.0.1:18081
ECLOUD_PUBLIC_TOKEN=<内部共享令牌>
ECLOUD_PANEL_HOST=0.0.0.0
ECLOUD_PANEL_PORT=8088
# 通知消息中附带的面板地址（可选，默认 http://127.0.0.1:8088）
ECLOUD_PANEL_URL=http://your-server:8088
# 政企版 token 有效期与提前刷新余量（秒，可选，默认 1800 / 120）
ECLOUD_ENT_TOKEN_TTL_SECONDS=1800
ECLOUD_ENT_TOKEN_REFRESH_MARGIN_SECONDS=120
# 政企版 CMSSZTE 桌面 Path B（默认启用；=0 关闭回退 HTTP desktopUptime）
ECLOUD_ENT_PATHB=1
ECLOUD_ENT_PATHB_VENDORS=CMSSZTE
ECLOUD_ENT_PATHB_HEART=35
ECLOUD_ENT_PATHB_TIMEOUT=300
# 政企版 ZTE 真实会话（默认启用；=0 关闭回退 HTTP desktopUptime）
ECLOUD_ENT_ZTE=1
ECLOUD_ENT_ZTE_VENDORS=ZTE
# ZTE 显示心跳频率与 CAG 建连超时（可选，默认 21Hz / 10s）
ECLOUD_ENT_ZTE_HEARTBEAT_HZ=21
ECLOUD_ENT_ZTE_DIAL_TIMEOUT=10
```

`/opt/ecloud-panel/data/public.env`：

```env
ECLOUD_WEBUI_TOKEN=<与上面相同的令牌>
ECLOUD_WEB_ACCOUNTS_DIR=/opt/ecloud-panel/data/public/web_accounts
ECLOUD_DATA_DIR=/opt/ecloud-panel/data/public
```

## 数据与安全

- 运行数据默认保存在 `data/`（可用环境变量 `ECLOUD_PANEL_DATA` 修改）：
  - 面板配置：`panel.json`、`panel_secret`、`notify.json`
  - 账号凭证：`public/web_accounts/`、`enterprise_accounts.json`（权限 600，请勿外传/提交 Git）
  - 公众版客户端会话：`public/web_accounts/<账号id>/client_session.json`（accessTicket、loginUid 等，权限 600，请勿外传/提交 Git）
  - 政企版 Path B 凭证：`ent_pathb/<账号id>/connectstr.plain`、`cloud_pc.json`（目录 700、文件 600，请勿外传/提交 Git）
  - 政企版 ZTE 会话状态：`ent_zte/<账号id>/request.json`、`status.json`、`worker.log`（目录 700、文件 600，request 含 token 请勿外传/提交 Git）
  - 缓存：`desktop_info.json`、`card_order.json`、`ka_stats.json`、`expiry_state.json`
- 面板使用管理密码登录；公网暴露建议配合 HTTPS 反向代理或限制来源 IP。
- 保活状态持久化：`keepalive_desired` 为真时，服务重启后会自动恢复各账号保活。
