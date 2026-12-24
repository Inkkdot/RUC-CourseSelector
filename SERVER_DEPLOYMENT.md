# 服务器持久化部署与优化指南

本指南基于 2026-12-24 对 `jw.ruc.edu.cn`（`2026-2027-2` 常规学期即选即得阶段）和 `cas.ruc.edu.cn` / `my.ruc.edu.cn` 的只读 CDP 实测结果编写，说明如何将 `RUC-CourseSelector` 稳定、低延迟、持久化地运行在服务器上。

> **风险与合规提示**：请勿将 `.data/` 目录（含会话令牌、浏览器 profile 与课程请求体）提交到代码仓库或分享给他人；选课自动化可能违反学校规定，请自行评估并承担风险。本项目严禁接入任何验证码识别/绕过或明文密码自动登录逻辑。

---

## 1. 新旧认证门户与两套教务子系统对比

| 维度 | 小学期系统（`Minjw`，参考 `ruc-sniper`） | 常规学期系统（`Njw2017`，本项目） |
| :--- | :--- | :--- |
| SSO 入口 | `/qsmart/sso/oauth2/login` | `/secService/oauthlogin2` |
| 认证门户 | 旧 `v.ruc.edu.cn`（静态图片验证码） | 新 `cas.ruc.edu.cn`（`my.ruc.edu.cn` 体系：短信/扫码/密码+captcha/`rememberMe` 7 天） |
| 凭据与续期 | `EL-ADMIN-TOEKN`（约 4h） | `localStorage["qzdatasoft"]` HS256 JWT（约 12h）+ 官方 `POST /secService/kaptcha/renew` |
| 业务接口 | `/minJwxt/mgmt/student/course/*` | `/resService/jwxtpt/v1/xsd/stuCourseCenterController/*` |
| 选课页验证码 | 无 | 无（`hasCaptchaElement: false`） |
| 开放时间（实测） | 按学期配置 | `xkcscode12 = "0"`（即选即得），`00:00–23:59` 开放至 `2026-12-25 17:00` |
| 网关限流 | 未暴露响应头 | `findXsxkjdByOne` / `findXkResList` 返回 `4000 / 30000ms`；全局识别 `HTTP_STATUS.429` |
| 失效错误码 | HTTP 401 | HTTP 200 + `{"errorCode":"security.httpstatu.401.1006"}` |

---

## 2. 三层持久化会话恢复架构（无密码、无绕过）

1. **Tier 1 — 官方 JWT 主动续期（纯 HTTP，最轻量）**
   - 后台每 60 秒检查 JWT `exp`；剩余不足 30 分钟时调用 `POST /secService/kaptcha/renew?resourceCode=resourceCode&t=<ms>`，成功则原子写回 `.data/query-session.json`。
   - 会话突然失效（`security.httpstatu.401.1006` / HTTP 401 / 3xx 跳转至 `cas.ruc.edu.cn` / `my.ruc.edu.cn` / `v.ruc.edu.cn`）时，先串行尝试一次 Tier 1 续期。
2. **Tier 2 — 7 天 `rememberMe` 静默 OAuth2 重进（可选，`--profile-reauth`）**
   - 在本地 `choose` 登录时勾选 **“7天内自动登录（`rememberMe`）”**。
   - 若 Tier 1 续期失败且启用了 `--profile-reauth`，启动一次性 headless 浏览器复用 `.data/browser-profile` 访问 `/secService/oauthlogin2`，利用有效 `rememberMe` Cookie 静默完成 OAuth2 302 跳转并重新抓取 `TOKEN` 与 `Cookie`。
   - **严格非绕过红线**：一旦检测到重定向至 `/cas/login`、`my.ruc.edu.cn/commoncallback`、`/auth/login` 或包含 `captcha` 的页面，立即中止并关闭浏览器，回落至 Tier 3。
3. **Tier 3 — Webhook 告警 + 热重载（`--watch-session`）**
   - 若前两层均失败，立即发送飞书/钉钉/Bark/通用 Webhook 告警，并进入 `waiting_session` 等待。
   - 在本地重新执行 `choose` 后运行 `deploy/sync_session.ps1` / `deploy/sync_session.sh`，远端 5 秒内自动热重载新会话并恢复监控。

---

## 3. 网络可达性与部署拓扑（已实测）

2026-12-24 通过 `check-host.net` 全球校外公网节点做了 24 组实测，**全部直连成功（24/24），校外访问无需校园网 VPN**：

| 探测目标 | 校外公网 IP | 实测结果（6 节点） |
| :--- | :--- | :--- |
| `https://jw.ruc.edu.cn/secService/oauthlogin2` | `106.120.213.214` | **6/6 返回 `HTTP 302 Found`** |
| `https://jw.ruc.edu.cn/resService/.../findKcInfoByflByRmdx` | `106.120.213.214` | **6/6 返回 `HTTP 200 OK`** |
| `https://my.ruc.edu.cn/` | 多线公网 CDN（`110.249.209.x` / `101.69.122.x` 等） | **6/6 返回 `HTTP 301`** |
| `https://cas.ruc.edu.cn/cas/login` | 多线公网 CDN（`120.192.84.x` / `183.47.237.x` 等） | **6/6 返回 `HTTP 200 OK`** |

- **推荐部署位置**：直接部署在北京 / 华北区域的公网云主机（如阿里云/腾讯云北京区）即可低延迟直连 `jw.ruc.edu.cn`（`106.120.213.214`），**无需配置 VPN 或代理**。
- `RUC_PROXY_URL` 仅作为可选配置保留（例如你希望自定义出口 IP 或经特定中转链路访问时）。
- 上线前仍可顺手执行一次连通性确认：
  ```bash
  curl -I --max-time 10 https://jw.ruc.edu.cn/secService/oauthlogin2
  ```

---

## 4. 策略与可观测性优化

- **分类合并轮询**：同分类多门课每轮共享一次 `findKcInfoByflByRmdx`。
- **Keep-Alive 连接池 + gzip**：标准库 `http.client` + `ssl` 持久连接复用（实测延迟从 `203 ms` 降至 `125 ms`），支持断线自动重连与代理 `CONNECT` 隧道。
- **抢课策略（`--strategy`）**：
  - `safe`（默认）：检测到余量后每轮提交 1 次。
  - `burst`：检测到余量后按 `--burst-count`（默认 `3`）和 `--burst-interval`（默认 `0.25s`）连击提交，遇到成功/已选/冲突/限流/会话失效立即终止连击。
- **余量变化统计（`.data/stats-history.json`）**：自动记录每次余量变化并在 `0 ↔ >0` 切换时打印 `OPENED` / `FILLED` 日志（每门课保留最近 240 条）。
- **心跳与日志**：`.data/status.json`（兼容 Docker `HEALTHCHECK`）+ `RotatingFileHandler`（5 MB × 5 份）。

---

## 5. 快速启动

```bash
# 1. 本地状态与会话只读校验
uv run main.py status
uv run main.py check

# 2. 演练（发现余量仅记录/通知，绝不提交）
uv run main.py run --schedule always --dry-run --once

# 3. 服务器持久化推荐启动（24h 五分钟窗口 + burst 策略 + 三层恢复 + 目标热重载）
uv run main.py run \
  --schedule window_24h_5min \
  --strategy burst --burst-count 3 --burst-interval 0.25 \
  --profile-reauth \
  --watch-session \
  --watch-targets

# 4. 按课程编号(kcbh) / 教学班号(kth) / 教学班 ID 自动定位并加入抢课（支持子分类自动区分）
uv run main.py add --code 21114947 --dry-run          # 仅预览匹配结果，不写入
uv run main.py add --code 00410448089                 # 唯一匹配时写入 targets.json 并更新模板，守护进程自动热重载
uv run main.py add --code 21114947,00410448089 --all  # 若同编号含多个教学班，显式全部加入
uv run main.py run --code 00410448089 --schedule always --dry-run --once  # 直接按编号单次演练
```

Docker Compose 与 `systemd` 模板见 `deploy/docker-compose.yml` 与 `deploy/ruc-course-selector.service`；本地会话同步脚本见 `deploy/sync_session.ps1` / `deploy/sync_session.sh`。

---

## 6. 全量课程放号规律只读实验（`observe` + `analyze`）

该模式 **100% 只读**（绝不调用 `saveStuXkByRmdx`），用于验证“整 5/10 分钟批量放号、放号延迟、夜间是否暂停释放”等假设：

```bash
# 1. 纯只读采集查询会话（无需点击“选课”，只需打开至少一个课程分类）
uv run main.py choose --observe-only

# 2. 自动发现当前选课阶段全部分类并持续差分观测（低负载 2 req/s，每 3 秒一轮）
uv run main.py observe --interval 3.0 --rps 2.0 --watch-session

# 可选：仅观测部分分类、限时 120 分钟、或做 isFresh=1 缓存对照
uv run main.py observe --categories 1,2,3 --duration-minutes 120 --is-fresh --out .data/release-events-fresh.jsonl

# 3. 统计分析：对比目标组（full_to_open 满员放出）与对照组（open_drop 未满退课）
uv run main.py analyze
uv run main.py analyze --file .data/release-events.jsonl --json
```

报告自动输出：
- 整 5 分钟 / 整 10 分钟边界 ±30s 占比与**随机均匀基准富集比**（`20.3%` / `10.2%`）；
- 边界后 `0–60s` 放号延迟的 `p10` / `median` / `p90`；
- 单轮批量释放数量均值（边界 vs 非边界）；
- `mod_300` 每 30 秒分桶、`minute % 10` 分布、以及 **24 小时与昼夜（07–23 vs 23–07）对比**。
