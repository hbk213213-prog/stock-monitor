# 📈 stock-monitor

> A股 / 港股 / 美股 / 场内ETF / 场外基金 / 加密 —— 一套代码，四种用法：**Hermes 工具、实时面板、定时巡检、MCP 服务**。
> 零 API key，零依赖（纯标准库），行情、K线、持仓盈亏、价格提醒全都自带。

[![CI](https://github.com/hbk213213-prog/stock-monitor/actions/workflows/ci.yml/badge.svg)](https://github.com/hbk213213-prog/stock-monitor/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.9%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Tests](https://img.shields.io/badge/tests-84%20offline-brightgreen)

---

## 它能干什么

| | |
|---|---|
| **多市场** | A股、港股、美股、场内ETF、场外基金净值、加密，还支持指数（上证/沪深300/创业板指） |
| **实时刷新** | 行情每 3 秒从数据源拉取（绕过缓存），SSE 推送到页面，不重载 |
| **真K线** | 分时 / 5·15·30·60分 / 日 / 周 / 月，含 MA5/10/20/60 与成交量 |
| **持仓盈亏** | 加权成本、总市值、当日盈亏；**跨币种按实时汇率折算** |
| **价格提醒** | 绝对价或涨跌幅，触发一次不重复，可重新武装 |
| **休市降噪** | 节假日日历内置，休市期间不误报、不空转 |
| **给别的 Agent 用** | MCP stdio 服务，Claude Desktop / Cursor / Codex 直接接 |
| **两套界面** | 新手看一条线和人话，老手切蜡烛+均线+成交量 |

---

## 安装

### 方式一：作为 Hermes 插件（完整体验）

```bash
git clone https://github.com/hbk213213-prog/stock-monitor.git
cp -R stock-monitor ~/.hermes/plugins/
hermes plugins validate ~/.hermes/plugins/stock-monitor
hermes plugins enable stock-monitor
```

新开会话后，对话里可直接说：

> 看看我持仓今天怎么样
> 把茅台加到自选，跌破 1400 提醒我

### 方式二：独立运行（不装 Hermes）

```bash
git clone https://github.com/hbk213213-prog/stock-monitor.git
cd stock-monitor
python3 -m stock_monitor quote 600519 hk00700 AAPL BTC fund:000001
```

只要 Python 3.9+，无第三方包。

---

## 快速上手

```bash
# 1. 实时面板（推荐）
hermes stock-monitor serve
#    → http://127.0.0.1:8770/  （也可 python3 -m stock_monitor serve）

# 2. 先生成静态快照看效果（单文件，可分享）
hermes stock-monitor dashboard

# 3. 加自选
hermes stock-monitor watch add 600519 hk00700 AAPL 510300 fund:000001 BTC
```

面板里可以：点行切 K 线、点周期切分时/日K/周K、切「专业」模式看均线和成交量、滚轮缩放、拖动平移、悬停看单根数据、搜索框按名称查新标的并一键加自选。

---

## 八个工具（对话里直接用）

| 工具 | 作用 |
|---|---|
| `stock_quote` | 多市场实时报价 |
| `stock_kline` | K线：分时 / 5·15·30·60分 / 日 / 周 / 月，含均线与汇总 |
| `stock_portfolio` | 持仓市值 / 盈亏 / 加权成本 |
| `stock_watchlist` | 自选增删查 |
| `stock_alerts` | 价格、涨跌幅提醒规则 |
| `stock_search` | 按名称/拼音/代码查标的（**录入前先搜，避免选错市场**） |
| `stock_monitor_run` | 单次巡检（为 cron 设计，休市自动降噪） |
| `stock_report` | Markdown 简报 |

---

## 代码写法

| 市场 | 写法 |
|---|---|
| A股 | `600519` `sh600519` `000001`（平安银行） `300750` `830799`（北交所） |
| 指数 | `sh000001`（上证） `000300`（沪深300） `399006`（创业板指） |
| 港股 | `hk00700` `700.hk` `00700` |
| 美股 | `AAPL` `usAAPL` `BRK.B` |
| 场内ETF | `510300` `159915` `518880`（自动识别） |
| 场外基金 | `fund:000001`（日净值 + 可用时盘中估值） |
| 加密 | `BTC` `ETH` `btc/usdt` `ETHUSDT` `SOL-USD` |

> `000001` 默认是平安银行；要上证指数请写 `sh000001`。

---

## 常用命令

```bash
# 行情
hermes stock-monitor quote 600519 hk00700 AAPL BTC

# 按名称查代码（防止选错市场：腾讯同时存在 hk00700 和 usTME）
hermes stock-monitor search 茅台

# K线
hermes stock-monitor kline 600519 --tf day
hermes stock-monitor kline 600519 --tf 5m --csv   # 导出 CSV

# 持仓（成本按每股/每份）
hermes stock-monitor portfolio --json

# 提醒
hermes stock-monitor alerts add 600519 --price 1400 --op "<"

# 巡检（为 cron 设计，休市自动降噪）
hermes stock-monitor monitor --json

# 导出 / 恢复 / 清理 / 自检
hermes stock-monitor export --format csv --out ~/持仓.csv
hermes stock-monitor import ~/backup.json
hermes stock-monitor prune --points 240
hermes stock-monitor doctor
```

所有子命令支持 `--json`，输出稳定，可直接被 Python / Node / Go / 任何语言解析。

---

## 面板

```bash
hermes stock-monitor serve          # 实时刷新 + K线（推荐）
hermes stock-monitor dashboard      # 静态快照，单文件可分享
```

**K线图**（点击任意行切换标的）：

| 周期 | 说明 |
|---|---|
| 分时 | 当日走势线 + 昨收虚线 |
| 5/15/30/60分 | 由当日逐分钟数据自聚合成蜡烛 |
| 日K / 周K / 月K | 真实 OHLC，默认前复权（`--adjust hfq/none` 可换） |

两种模式，同一个按钮切换：

- **简洁**（默认，给新手）：分时用一条线而不是每根蜡烛，读数写成「较昨收 -0.97%　区间最高 1472，最低 1455，波动 1.17%」
- **专业**：蜡烛图 + MA5/10/20/60 + 底部成交量柱 + 十字光标明细

交互：滚轮缩放、拖动平移、`＋`/`－`/`⟲`、悬停看单根数据、搜索框查新标的并可一键加自选。

**实时性：**

| 环节 | 间隔 |
|---|---|
| 行情拉取 | 3 秒（腾讯 tick 频率，缓存完全绕过） |
| 推送到页面 | 3 秒（SSE，不重载） |
| K线 | 15 秒（独立缓存，避免页面刷新拖垮上游） |

面板顶部显示两个时间：`更新于`（我们拉的）和 `数据 11:25:24`（**数据源成交时间**）。

---

## 给其他 Agent 用（MCP）

```bash
hermes stock-monitor mcp             # stdio
python3 -m stock_monitor mcp         # 不装 Hermes 也能跑
python3 -m stock_monitor mcp --transport http --port 8765
```

```json
{
  "mcpServers": {
    "stock-monitor": {
      "command": "python3",
      "args": ["-m", "stock_monitor", "mcp"],
      "cwd": "/path/to/stock-monitor"
    }
  }
}
```

暴露同样 8 个工具，与 Hermes 共用同一份状态文件。

---

## 定时巡检

在 Hermes 里用 `cronjob` 工具：

```
schedule: "*/10 9-15 * * 1-5"
prompt:   "运行 stock_monitor_run，有异动或触发提醒就用中文简报，并说明对持仓的影响"
```

休市时返回 `stale: true`，不重复触发提醒。

---

## 数据源

按顺序尝试，第一个成功的胜出。**全部免费公开接口，无需注册。**

| 源 | 覆盖 | 说明 |
|---|---|---|
| 腾讯行情 | A股 / 港股 / 美股 | 实时，含换手率、涨跌停 |
| 东方财富 | A股 / ETF 兜底 | 偶发限流，带重试 |
| 天天基金 | 场外基金 | 日净值 + 盘中估值 |
| 币安 → OKX | 加密 | 互为兜底 |

**接自己的券商**：写一个类（`name`、`markets`、`fetch(syms)`），或在配置里指向外部命令：

```json
{"custom_providers": {"my-broker": {"command": ["my-cli", "--json"]}}}
```

输出 `{"quotes": [{"symbol": "...", "price": 1.23, ...}]}` 即可接入，无需改代码。

**上游保护**：1 秒最小请求间隔（带锁）、失败指数退避、双源切换。被限流时明确显示「数据源限流冷却中，N 秒后重试」，不会假装有数据。

---

## 已知限制

- **美股没有免费的分时/分钟数据源**。选美股时分时和小周期会自动回退到日K并说明原因。
- 免费接口没有 SLA，重要交易请以券商行情为准。
- 场外基金成本按**净值**填，不是总投入金额。
- 提醒触发一次后需要重新武装（`alerts` remove 后重加，或 `rearm`）。
- **跨币种折算**：汇率拿不到时该笔不计入合计并明确提示，不会假装有数。

---

## 状态文件

所有入口共用一个目录，不会出现两套账：

```
~/.hermes/plugin-data/stock-monitor/state.json     # 持仓、自选、提醒
~/.hermes/plugin-data/stock-monitor/live.json      # 后台 ticker 快照（可选）
```

用 `STOCK_MONITOR_HOME` 可以覆盖（测试/多套配置时有用）。

后台常驻（可选）：

```bash
python3 -m stock_monitor live start       # 后台写入 live.json
python3 -m stock_monitor live status
python3 -m stock_monitor live stop
```

---

## 开发

```bash
make test      # 84 个离线测试，不发网络请求
make smoke     # 六个市场各取一个真实标的，确认数据源都通
```

```
stock-monitor/
├── plugin.yaml          # 插件清单（declared tools）
├── __init__.py          # register(ctx)：8 个工具 + /stock + CLI
├── core.py              # 状态、盈亏、汇率折算、提醒、报告
├── providers.py         # 数据源 + 代码归一化
├── klines.py            # K线 / 分时 / 均线 / 限流保护
├── fx.py                # 汇率
├── market_hours.py      # 交易时段 + 节假日
├── live.py              # 后台 ticker
├── dashboard.py         # 面板服务（SSE）
├── chart.py             # K线图前端（蜡烛/均线/成交量/十字光标）
├── mcp_server.py        # MCP 接口
├── skills/              # 给 Agent 用的使用说明
└── tests/               # 离线测试
```

CI 在 Ubuntu 和 macOS 上跑 Python 3.9 / 3.11 / 3.12 / 3.13。

---

## License

MIT
