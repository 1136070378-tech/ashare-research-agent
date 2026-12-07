# A 股 AI 研报平台（中文版）

> **这是 FinRobot 的修改衍生版，不是 FinRobot 官方产品**，与 AI4Finance Foundation 无隶属或背书关系。
> 上游项目：<https://github.com/AI4Finance-Foundation/FinRobot>（Apache 2.0，许可证与 NOTICE 已完整保留）。
> 详见 [NOTICE](NOTICE) 中的修改清单。

单端口 HTTP 服务：中文界面 + 研报引擎 + A 股数据源（东方财富，腾讯行情备源），
可本机运行，也可发布为在线链接。

## 相对上游改了什么

| 改动 | 说明 |
|---|---|
| A 股数据源 | 新增引擎原生 `EastMoneyProvider`，注册在 provider 链首位；非 A 股自动回落 yfinance |
| 界面语言 | 全量中文化（zh-CN） |
| 计价币种 | 股价、估值、图表、说明统一为人民币 `¥ / CNY` |
| 研报模块 | 新增「新闻催化剂」与「监管公告」两章 |
| 部署形态 | 新增单端口 Web 入口 `main.py`（访问口令 + 静态前端托管）与 `run-local.sh` |

## 快速开始（本机）

```bash
# 1. 依赖（国内网络强烈建议用镜像，官方源极慢）
python3 -m venv .venv && source .venv/bin/activate
pip install --index-url https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt

# 2. 密钥（二选一）
export FINROBOT_DEEPSEEK_KEY='sk-...'      # 方式一：环境变量
# 方式二：已有本机 FinRobot 配置时，run-local.sh 会自动读 ~/.finrobot/.secrets

# 3. 启动
bash run-local.sh        # 默认 http://127.0.0.1:8000
```

启动时终端会打印本次的访问口令（未显式设置 `FINROBOT_ACCESS_CODE` 时随机生成，
每次启动都不同）。接口调用需带上它：

```bash
curl -H "X-Access-Code: <终端打印的口令>" http://127.0.0.1:8000/api/...
```

要求 Python ≥ 3.11（实测 3.13.12）。

## 与本机版的区别

| | 本机版 | 在线版 |
|---|---|---|
| 前端 | Vite dev server（5173） | 构建产物 `static/`，由本进程托管 |
| A 股数据 | Vite 中间件拦截浏览器请求 | 引擎原生 `EastMoneyProvider` |
| 后端 | 打包 sidecar 二进制 | 源码 `finrobot/` + uvicorn |
| 密钥 | `~/.finrobot/.secrets` | 环境变量注入 → 同一文件格式 |
| 访问控制 | 本机 loopback | **访问口令**（必须） |

## 为什么必须设访问口令

DeepSeek 额度是计费的。链接一旦外泄，任何人都能无限触发研报生成（每份约 2–3 分钟、
消耗大量 token）。**未设置 `FINROBOT_ACCESS_CODE` 时服务会拒绝所有 AI 请求**（fail-closed），
只有 `/health` 和静态资源可访问。

## 环境变量

| 变量 | 必需 | 说明 |
|---|---|---|
| `PORT` | 平台注入 | 监听端口 |
| `FINROBOT_ACCESS_CODE` | **是** | 访问口令。请求需带 `X-Access-Code` 头或 `?code=` 参数 |
| `FINROBOT_DEEPSEEK_KEY` | **是** | DeepSeek API key，启动时写入 `~/.finrobot/.secrets`（0600），不落 `settings.json` |
| `FINROBOT_PUBLIC_HOST` | 建议 | 部署域名，用于 TrustedHost 白名单。不设则放行全部 Host |

## 启动（部署环境）

```bash
FINROBOT_ACCESS_CODE='你的口令' \
FINROBOT_DEEPSEEK_KEY='sk-...' \
FINROBOT_PUBLIC_HOST='your-app.example.com' \
python main.py
```

## A 股 provider

`finrobot/engine/data/providers/eastmoney_provider.py`，注册在 provider 链**首位**：

- A 股代码 → 东财取数；非 A 股 → 抛 `ProviderError`，DataLayer 自动落到 yfinance
- **无需 API key**，全部为公开接口
- 亏损公司 `pe_ratio` 置 `None`（PE 在净利润为负时无经济含义），不取绝对值、不编造

支持的 `DataType`：`PRICE` / `QUOTE` / `PRICE_RANGE` / `FINANCIALS` / `NEWS` / `PROFILE` /
`PEER_CANDIDATES` / `FORWARD_ESTIMATES` / `DIVIDENDS`，另有 `fetch_filings()` 取监管公告。

### 实测踩过的坑（代码注释里也有）

1. **同业筛选必须同时按 `BOARD_NAME` 和 `TRADE_DATE` 过滤**。该表每只股票保留历史估值序列，
   只按行业过滤时 200 行会被一只票的历史行占满（实测唯一股票数 = 1）；加上交易日过滤后
   同一行业返回 26 只唯一股票。
2. **不能拉全市场估值快照**。`pageSize=500` 就 30s 超时，必须服务端过滤。
3. **公告类型在 `columns[0].column_name`**（嵌套数组），顶层 `column_name` 为 `None`。
4. **ticker 写法要归一**。`600519` / `600519.SH` / `600519.SS` / `SH600519` 都接受；
   `ticker_variants()` 返回全部变体供缓存一次写全，避免「预热写 `000505`、研报读
   `000505.SZ`」命中过期数据。
5. **东财行情接口会对部分 IP 直接断连**（`RemoteProtocolError`，无响应体，重试无效）。
   已加腾讯 `web.ifzq.gtimg.cn` 前复权日线作为备源，口径一致。
   腾讯 `param` 必须写成 `symbol,day,,,limit,qfq`——起止日期要么都给要么都不给，
   只给起始日会返回 `{"code":1,"msg":"bad params"}`。
6. **公司名要从估值表取**。`RPT_F10_CORP_BASICINFO` 对多数 A 股已不返回数据，
   改读 `RPT_VALUEANALYSIS_DET.SECURITY_NAME_ABBR`。
7. **行情页的市值/公司名依赖财务缓存**。引擎的 `/price` 路由从 financials cache 补这两项，
   所以要先请求一次 `/financials`，否则首次打开行情页这两项为空（引擎既有设计，非缺陷）。

## 数据口径

- provider 返回**人民币原值**，`reporting_currency` / `quote_currency` 如实填 `CNY`。
  USD 折算由引擎既有 `normalize_financials_to_usd()` 负责。
- 前瞻盈利预测：东财一致预期需付费接口，**不提供**，如实返回空 + warning，
  绝不用 TTM 冒充 forward。

## 目录

```
main.py                     启动入口（口令中间件 / TrustedHost / 静态托管）
run-local.sh                本机一键启动（自动读本机已有密钥）
requirements.txt            依赖
static/                     前端构建产物（vite build，VITE_API_BASE="" 同源）
finrobot/                   引擎源码
  engine/data/providers/eastmoney_provider.py   ← A 股 provider
  engine/data/factory.py                         ← provider 链注册
```

## 安全

- **密钥绝不入库**。`.gitignore` 已排除 `.secrets` / `.env` / `*.key` 等；
  密钥只存在于本机 `~/.finrobot/.secrets`（0600）或环境变量。
- 部署时请务必设置 `FINROBOT_ACCESS_CODE`，否则服务 fail-closed 拒绝所有 AI 请求。

## 免责声明

本项目生成的研报含 AI 生成内容，**不构成投资建议**。A 股数据来自公开接口，
不保证准确性、完整性或时效性。投资决策请咨询持牌专业人士。

## 许可证

Apache License 2.0（与上游一致）。保留上游 `LICENSE` 与 `NOTICE`，
衍生修改说明见 [NOTICE](NOTICE)。
