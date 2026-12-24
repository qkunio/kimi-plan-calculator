# kimi-plan-calculator

每天北京时间 **11:23**（错开整半点高峰，预计 11:26–11:35 送达）自动测量 Kimi Code 订阅套餐（当前跟踪：**Pro199新套餐 · `k3.1-pro` 和 `k3.2-flash`**）的**输入 / 缓存读取 / 输出**每 1M Token 消耗额度单价，折算满额 Token 与等效 API 价值，将原始测量数据与历史序列持久化到仓库，并通过飞书交互卡片（Card JSON 2.0）推送日报及 7 日趋势图。

欢迎查看代码、核对 `data/daily/*.json` 原始快照并提交 Issue / PR 指出算法漏洞！

---

## 测量原理与算法设计

Kimi 后端不会直接公布套餐总配额绝对值，但向客户端暴露两个精确信号：
1. **每次推理的精确 Token 消耗**：直连 `POST https://api.kimi.com/coding/v1/chat/completions` 返回 `prompt_tokens`、`cached_tokens`、`completion_tokens`（其中 `input_other = prompt_tokens - cached_tokens`）。
2. **账号套餐已用比例**：直连 `GET https://api.kimi.com/coding/v1/usages` 返回 `limit_5h.used_ratio`、`limit_month_total.used_ratio`、`limit_month_code.used_ratio`（精确到 4 位小数，即 `1 bp = 0.0001 = 0.01%` 额度）。

### 1. 四组正交控制变量探针（`src/kimi_plan_calculator/probe.py`）

每次测算共采集 5 个连续额度快照（`s_0 … s_4`），中间执行 4 个相互正交的探测块：

| 探测块 | 目的 | 构造方式 | 典型 Token 量 | 5h 额度消耗 |
| :--- | :--- | :--- | :--- | :--- |
| Block 1 (`input_block`) | 孤立求解 `input_other` | 随机唯一长前缀 + `max_tokens=1` | ~55k input, 0 cache, ~2 output | ~1.5% |
| Block 2 (`cache_block_16x`) | 高信噪比求解 `cache_read` | 连续 16 次命中同一缓存前缀 + `max_tokens=1` | ~1k input, **~880k cache**, ~35 output | ~0.16% |
| Block 3 (`output_block`) | 孤立求解 `output` | 极短 Prompt + `max_tokens=3000` | ~100 input, 0 cache, ~3k output | ~0.70% |
| Block 4 (`mixed_check`) | 独立交叉验证 & 并发污染检测 | ~18k 新输入 + `max_tokens=800` | ~18k input, 0 cache, ~800 output | ~0.68% |

> Pro 单轮测量消耗约 **3.0%** 的单次 5h 额度、约 **0.24%** 的月度总额度。

### 2. 为什么不用朴素逐段差分 OLS？（算法审计关键改进）

`used_ratio` 只保留 4 位小数（每次读数带 `ε_k ∈ [-0.5 bp, +0.5 bp]` 的舍入误差）：

1. **累计回归 + 初始量化偏移项 `b_0`**（`src/kimi_plan_calculator/solver.py`）：
   - 若对相邻差值 `r_k - r_{k-1}` 做回归，舍入噪声方差会翻倍（`2σ²` 且相邻负相关）。
   - 改为对累计增量拟合：
     $$r_k - r_0 = \mathbf{C}_k \cdot \mathbf{w} + b_0 + \varepsilon_k,\quad b_0 = -\varepsilon_0 \in [-0.5, +0.5]\text{ bp}$$
     其中 $\mathbf{C}_k$ 为第 $k$ 个快照前的累计 Token 向量（单位：百万 tokens）。
2. **线性规划（LP）严格误差界与并发污染检测**：
   - 在全部快照上联立约束 $|(\mathbf{C}_k \cdot \mathbf{w} + b_0) - (r_k - r_0)| \le 0.5\text{ bp}$ 与 $\mathbf{w} \ge 0$，求解每个单价的精确可行区间 `[low, high]`。
   - 若测算期间账号存在**其他设备的并发请求**，或发生 **5h 窗口重置**（已容忍 `reset_time` 后端 ±2s 抖动，仅当跳变 >120s 时判定为重置），LP 将不可行或最大残差 > `0.65 bp`，程序自动重试并在日报中标注告警。
3. **消除低信噪比偏差（缓存累加）**：
   - 实测发现 `k3.1-pro` 的缓存命中单价约为未缓存输入的 **`1/200`**（约 `0.13%` 5h/1M）。单次 80k 缓存仅动 `~1 bp`，极易被 `±0.5 bp` 舍入误差淹没；通过 `max_tokens=1` 连续累加至 ~880k 缓存读取，将误差压到 `±4%` 以内，同时已通过「12 次极小请求对照实验」验证不存在按请求次数的固定底费。
4. **月额度换算**：
   - 月额度约为 5h 额度的 `~12.4` 倍，单块增量过粗；因此取整轮累计比值 `α = Δlimit_month_total / Δlimit_5h` 缩放高精度 5h 单价，大幅降低月单价抖动。

### 3. 满额 Token、等效 API 价值与缩水判定（`src/kimi_plan_calculator/report.py`）

- **典型 Coding 场景折算**（未缓存输入 `2.5%`、输出 `0.5%`、缓存命中 `97%`，三项合计 `100%`）：
  - 综合额度消耗率：$Q = 0.025\,p_{\text{in}} + 0.97\,p_{\text{cache}} + 0.005\,p_{\text{out}}$（%/1M Token），对应满额 Token 为 $T = 100 / Q\text{ MTok}$；
  - 参考官方 API 定价折算等效 API 价值：
    - `kimi-k3.1-pro`（输入 `¥13.00/MTok`、输出 `¥68.00/MTok`、缓存命中 `¥1.30/MTok`），混合单价为 `¥1.926/MTok`，折算等效 API 价值 $V = T \times 1.926$ 元；
    - `kimi-k3.2-flash`（输入 `¥2.00/MTok`、输出 `¥8.00/MTok`、缓存命中 `¥0.04/MTok`），混合单价为 `¥0.1288/MTok`，折算等效 API 价值 $V = T \times 0.1288$ 元。
- **单场景满额 Token 表**：按 `若全为输入 / 若全为缓存 / 若全为输出` 分别给出 5h 与月满额 Token，并在第 2 日起于括号内以涨红跌绿标出较昨日变化百分比。
- **缩水判定防抖**：以与下方金额同口径的综合满额 Token / 等效 API 价值变化作为判定依据，确保结论与涨跌方向严格一致。为避免 4 位小数舍入与模型输出波动造成误报，设定合理波动范围：**5h 综合额度变化超过 ±5.0%** 或 **月综合额度变化超过 ±10.0%**，且**两日 LP 量化误差可行区间互不重叠**时，才判定为「缩水了 / 增加了」；范围内统一输出「无明显变化（正常波动范围内）」。
- **展示节奏**：第 1 天不展示结论与同比涨跌；前 4 天不展示 7 日趋势图，第 5 天起自动生成并嵌入 7 日趋势图。

---

## 数据存储结构

- `data/daily/YYYY-MM-DD.json`：当日完整原始快照、各探测块精确 Token、累计 OLS 拟合值、LP 可行区间与残差
- `data/history.json` & `data/history.csv`：按日期递增的历史单价序列
- `charts/latest_7d.png`：近 7 日三项单价双轴趋势图（含 5h 量化误差带，第 5 日起生成）

---

## 快速部署（GitHub Actions + 飞书 CLI）

### 1. 获取独立的 Kimi OAuth 凭证（不挤掉本地 CLI）

Refresh token 与签发时的 `device_id` 绑定，且每次刷新都会轮换旧 token。请在本机运行一次登录助手，为 GitHub Actions 签发**独立设备凭证**：

```bash
pip install -e .
python scripts/kimi_login.py
```

### 2. 获取飞书 User 身份凭证（以本人名义发外部话题群）

由于外部用户群（如「Kimi Code用户群」话题群）无法拉入自定义应用机器人，推荐使用 **飞书 User 身份（`im:message.send_as_user` + `im:resource` + `offline_access`）** 以你本人名义发新话题：

```bash
python scripts/feishu_user_login.py --set-gh-repo qkunio/kimi-plan-calculator
```

该脚本会签发不绑定本机硬件 DPoP 的便携 `FEISHU_USER_REFRESH_TOKEN`，供 Ubuntu GitHub Actions 每日刷新并自动轮换回写。

### 3. 配置 GitHub 仓库 Secrets

在仓库 `Settings → Secrets and variables → Actions` 中添加：

| Secret 名称 | 必填 | 说明 |
| :--- | :--- | :--- |
| `KIMI_REFRESH_TOKEN` | 是 | 由 `scripts/kimi_login.py` 生成的独立 refresh token |
| `KIMI_DEVICE_ID` | 是 | 由 `scripts/kimi_login.py` 生成的独立 device_id |
| `GH_SECRETS_TOKEN` | 强烈推荐 | 具有本仓库 `Secrets: Read and write` 权限的 Fine-grained PAT，用于每日 OAuth 轮换后自动回写最新 `KIMI_REFRESH_TOKEN` 与 `FEISHU_USER_REFRESH_TOKEN` |
| `FEISHU_APP_ID` | 是 | 飞书自建应用 App ID |
| `FEISHU_APP_SECRET` | 是 | 飞书自建应用 App Secret |
| `FEISHU_USER_REFRESH_TOKEN` | 外部话题群必填 | 由 `scripts/feishu_user_login.py` 签发的便携用户刷新凭证（以你本人名义发话题；未设置时自动回退为机器人模式） |
| `FEISHU_CHAT_ID` | 是 | 推送目标 ID：支持个人私聊 `open_id`（`ou_xxx`，走机器人 `tenant_access_token` 永不过期）或内部群 `chat_id`（`oc_xxx`） |

### 4. 本地测试

```bash
pip install -e .
pytest tests/
# 从已有历史记录预览文案与图表（不消耗 Kimi 额度）
kimi-plan-calculator render --data-dir data --chart-out charts/latest_7d.png --report-out out/report.md
```

### K3.2 Flash 监控

每天串行测量主模型和 Flash，合并为一张飞书卡片，只有两个模型都有同日数据时才发送。Flash 额外消耗订阅额度，实耗取决于模型。Flash 的历史和快照存入 `data/k3.2-flash/`，趋势图为 `charts/k3.2-flash_7d.png`，并按 `kimi-k3.2-flash` 官方 API 定价以与 Pro 相同的格式折算等效 API 价值。

手动运行时用 `model_scope` 选择 `both`、`primary` 或 `flash`。单独试测 Flash 时选 `flash` 并勾选 `skip_feishu`。如服务端模型 ID 有变化，可设置仓库变量 `KIMI_FLASH_MODEL`。本地运行可用 `MODEL_SCOPE=flash bash scripts/daily.sh measure`。
