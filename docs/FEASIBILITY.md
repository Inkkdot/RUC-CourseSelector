# 架构与落地可行性评估报告

本文档系统评估 **RUC-CourseSelector** 在 **分发部署、本机笔记本 vs 云端、扩展与功能开关、图形化管理界面、GitHub 开源仓库** 五个维度的工程可行性、核心权衡与已落地实现。

---

## 1. 分发可行性（Distribution）

**结论：高可行性（零重依赖 + 标准库优先，分层分发最稳妥）。**

本项目核心网络、GUI、配置、通知、统计、观测模块均仅依赖 Python 3.11+ 标准库，仅保留 2 个轻量跨平台依赖（`websocket-client` 与 Windows 下的 `pyreadline3` / `tzdata`），因此可以按目标人群选择四层分发方式：

| 分发层级 | 产物形式 | 目标用户 | 优点 | 局限与风险 | 仓库实现 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **L1 源码 + `uv`** | `git clone` + `uv sync` | 开发者 / 极客 | 体积最小、可审计、更新最快 | 需安装 `uv` | `pyproject.toml` (`ruc-course` 入口) |
| **L2 一键启动脚本** | `scripts/start_gui.bat` / `.sh` | 普通同学 | 双击自动建环境并打开本地 Web UI | 首次启动需联网下载 Python/依赖 | `scripts/start_gui.{bat,sh}` |
| **L3 单文件 EXE** | PyInstaller 打包 | 零基础 Windows 用户 | 免装 Python / `uv`，拷贝即用 | 未签名 EXE 易触发 SmartScreen / 杀软误报；仍需本机 Chrome/Edge | `deploy/build_exe.ps1` |
| **L4 容器 / 守护服务** | Docker / `systemd` | 服务器 24×7 运行 | 开机自启、进程隔离、日志轮转 | 需单独同步会话（`sync_session.*`） | `deploy/Dockerfile`, `deploy/*.service` |

**推荐组合**：对外主推 **L2 一键启动脚本**（开源透明、零杀软误报），有免环境诉求时再按需用 **L3** 构建本地 EXE；长期挂机场景使用 **L4**。

---

## 2. 本机笔记本电脑部署 vs 云端服务器部署

**结论：两者均完全可行；普通同学推荐「本机笔记本 + 防休眠 + Web GUI」，全天候高可靠抢课与放号观测推荐「北京区域云主机」。**

基于 2026-12-24 实测，教务门户（`jw.ruc.edu.cn`）与统一身份认证（`cas.ruc.edu.cn` / `my.ruc.edu.cn`）均可在校外公网直连，无需 VPN，但两种部署形态在 **IP 绑定、电源管理与网络切换** 上差异显著：

| 评估维度 | 本机笔记本部署 | 云端服务器部署（北京/华北区域） |
| :--- | :--- | :--- |
| **SSO 登录与 7 天 `rememberMe`** | 极佳：本地有真实 Chrome/Edge，Tier 2 静默续登最顺滑 | 需在本地经隧道签发同出口 IP 会话并上传 `.data/query-session.json` |
| **IP 绑定 / 代理切换风险** | 中等：切换代理出口（如直连↔境外节点）会立刻触发 `token无效` | 低：公网出口 IP 长期固定，JWT 12h + Tier 1 自动续期极其稳定 |
| **夜间 24×7 稳定性** | 依赖供电与防休眠；合盖/断网/重启会中断 | 极高：`systemd` / Docker 开机自启 + 26 MB 内存占用 |
| **网络延迟** | 取决于校园网/家庭宽带/代理质量 | 实测北京云主机 Keep-Alive 暖连接约 **18–19 ms** |
| **隐私安全边界** | 最优：`.data/` 永不离开个人电脑 | 需妥善保护服务器 SSH 密钥与 `chmod 600` 文件权限 |
| **硬件/经济成本** | 零额外费用 | 需一台轻量云主机 |

**本机笔记本配套优化（已实现）**：
- **防休眠控制器**（`src/power.py`）：Windows 下调用原生 `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` 防止系统自动睡眠（`--keep-awake` 或 GUI 开关）；macOS 可配合 `caffeinate -i`。
- **校园网IPv4/代理提示**：若切换代理节点导致出口 IP 变更，请在浏览器重新登录或将 `jw.ruc.edu.cn` / `cas.ruc.edu.cn` 固定走同一出口。

---

## 3. 扩展与功能开关可行性（Extensions & Feature Toggles）

**结论：高可行性（低侵入配置文件 + 异常隔离插件钩子）。**

### 功能开关体系（`src/config.py` → `.data/config.json`）
- 内置 **11 项布尔开关**（`enable_selector`、`enable_observer`、`enable_auto_renew`、`enable_profile_reauth`、`enable_watch_session`、`enable_watch_targets`、`enable_burst`、`enable_dry_run`、`enable_webhook`、`enable_keep_awake`、`enable_plugins`）以及时间窗、限速、Burst、Webhook、代理、启用扩展列表等运行参数。
- **清晰优先级链**：`命令行显式参数 > 环境变量 (RUC_*) > .data/config.json > 代码默认值`，完全向后兼容既有 CLI 与 `systemd` 脚本。
- **三种操作方式**：CLI（`main.py config show/set/reset`）、Web GUI 可视化开关面板、直接编辑 `.data/config.json`。

### 插件扩展体系（`src/extensions.py`）
- 自动扫描仓库 `extensions/` 与用户私有 `.data/extensions/` 下的 `.py` 插件；**未启用插件仅做 AST 静态元数据读取，不执行 `import`**，降低安全风险。
- 支持 5 个标准钩子（同步或 `async` 均可）：`on_startup`、`on_available`、`on_submit_result`、`on_seat_change`、`on_session_expired`。
- 每个钩子调用均被独立 `try/except` 包裹，**单个插件报错绝不会中断抢课或观测主流程**。
- 已内置 2 个实用示例插件：
  - `extensions/desktop_beep.py`：发现余量/抢课成功时播放桌面提示音（零依赖）。
  - `extensions/csv_exporter.py`：将 `observer` 捕获的放号事件实时追加写入 `.data/seat-changes.csv`，方便 Excel/Pandas 分析。

---

## 4. 图形化管理界面可行性（GUI）

**结论：采用「零依赖本地 Web GUI」方案综合性价比最高。**

| 技术选型 | 打包体积 | 跨平台一致性 | 离线/无 CDN | 远程管理（SSH 隧道） | 开发维护成本 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Tkinter | 小 | 较差（高分屏/主题陈旧） | 是 | 否 | 中 |
| PyQt / PySide | 大（+80–150 MB） | 好 | 是 | 否 | 较高 |
| Electron / Tauri | 极大（+150 MB）或需 Rust 工具链 | 好 | 是 | 否 | 高 |
| **零依赖本地 Web UI（已采用）** | **0 MB 额外依赖** | **极好（复用系统浏览器）** | **100% 离线** | **完美（`ssh -L 18080:127.0.0.1:18080`）** | **极低** |

**安全与功能设计（`src/gui.py` + `src/gui_ui.py`）**：
- 默认仅绑定回环地址 `127.0.0.1`，不向局域网或公网暴露端口。
- 每次启动生成随机 48 位十六进制 CSRF 令牌（`X-GUI-Token`），所有 `POST`/`DELETE` 接口严格校验（缺失/不匹配直接返回 HTTP `403`）。
- 任意 API 响应与日志接口均严格脱敏，**永不返回原始 `TOKEN`、`Cookie`、`Authorization` 或密码**。
- 覆盖核心工作流：会话健康与 JWT 寿命进度条、一键查课/加课（支持子分类 `xxklbcode` 区分）、启停抢课与观测器、11 项功能开关与插件启停、原生 SVG 放号规律图表（`mod_300` 30s 分桶 + 24h 分布）与实时日志。

---

## 5. 作为 GitHub 开源仓库的可行性与合规评估

**结论：适合作为公开技术研究与学习仓库发布，需严格遵守归属致谢、隐私零泄露与校规风险提示。**

1. **上游归属与开源许可**：
   - 本项目衍生自 `functionx37/RUC-CourseSelector`（上游未附带 LICENSE 文件），并参考 `panjd123/RUC-CourseSelectionTool`。
   - 因此 **不擅自宣称 MIT/Apache 等新许可证替换上游权利**，在 `README.md` 醒目保留上游来源与致谢，并在本地 Git 保留 `upstream` remote。
2. **隐私与凭据零泄露基线**：
   - `.gitignore` 严格忽略 `.data/`、`.env`、`*.log`、`*.bak`、`*.spec`。
   - 测试夹具全部脱敏为占位 ID，提交前执行自动化正则扫描确保无公网服务器 IP、学号、培养方案 ID、JWT、Cookie、SSH 密码或 GitHub Token。
   - 提交身份使用 GitHub `noreply` 邮箱，避免泄露个人或校园邮箱。
3. **非绕过与合规声明**：
   - 仅支持用户手动完成统一身份认证（含验证码/短信/扫码），严禁任何验证码识别、绕过或明文密码自动登录逻辑。
   - 明确标注自动化选课可能违反学校规定，风险由使用者自行承担。
4. **CI 自动化质量保障**：
   - `.github/workflows/ci.yml` 在 `ubuntu-latest` 与 `windows-latest` × Python `3.11 / 3.12` 矩阵上自动运行全部无浏览器单元与集成测试。
