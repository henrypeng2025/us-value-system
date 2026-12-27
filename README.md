# 美股价值投资系统（us-value-system）

每周从标普500全部成分股里，客观筛出"比内在价值明显便宜、而且便宜不是因为生意变坏"的股票。
这是估值和排雷的决策辅助：不给买卖信号，不给仓位建议，不接券商接口，不自动交易。

## 现在做到哪了

- 第一期（数据底座）：2026-12-26 过关。每周自动下载标普500成分股、SEC 财报、股价和10年期美债利率，并检查数据完整不完整、新不新、口径对不对。
- 第二期（估值和排雷）：五项估值、红旗、候选名单、AI成长名单、观察表和跟踪表，2027-01-02 起每周六正式出名单。**规则还没回测，只当参考。**
- 第三期（回测）、第四期（每周报告）还没开始。

规则全文见 `docs/设计说明书.md`。

## 跟其它系统的关系

这个仓库完全独立：不在美股监控（us-market-monitor）和A股监控（a-share-monitor）里加任何东西，也不改它们。

## 隐私

仓库是公开的，所以这里只放代码和全市场的客观数据：
- 用户的持仓、资产、账户和任何个人信息都不进仓库；7档估值的结果、估值日志和周报也不进仓库。
- SEC 要求的联系邮箱放在 GitHub 加密设置（Secrets）里，不写进代码，不打印。
- Norgate 的任何数据都不进仓库（许可规定）。
- 每次提交前自动跑隐私检查（`tools/privacy_check.py`），查出问题就不提交。

## 运行

- 每周六下午（悉尼时间）自动运行；没成功的话，周日上午补跑一次（`.github/workflows/weekly.yml`）。
- 推到 `dev` 分支会用真实数据试跑，结果只留在 dev 分支（`.github/workflows/dev-test.yml`）。
- 本地：`python -m value.run`（需要环境变量 `SEC_CONTACT_EMAIL`）；测试：`python -m pytest -q`。

## 输出（data/latest/）

| 文件 | 内容 |
| --- | --- |
| companies.csv | 本周成分股名单（多类股票合并成一家公司） |
| fundamentals.csv | 每家公司最近12个月的财报数字、资产负债表、股数、市值、企业价值（股价是第三方行情，不写进文件） |
| health.md / health.json | 数据健康报告：完整率、各字段覆盖、历史深度、有问题的公司 |
| spot_check.md | 抽查核对表：10家公司的每个数字，附期间、标签和 SEC 原文链接 |
| candidates.md | 本周名单一页看完：候选、AI成长名单、疑似价值陷阱、观察表、暂不适用、跟上一期比的变化 |
| candidates.csv | 候选（最多20家），按综合分排 |
| ai_growth.csv / ai_others.csv | AI成长名单（一档、二档）；没进名单的 AI 相关公司和原因 |
| traps.csv | 疑似价值陷阱：便宜，但有2面及以上红旗 |
| watchlist.csv | 观察表：没过门槛的公司，还要跌多少才过 |
| not_applicable.csv | 暂不适用：亏损、缺数据、口径混用的 |
| changes.csv | 跟上一期比，新进、退出和原因 |
| tracking.csv | 跟踪表：每期名单之后1、3、6、12个月跟标普500比 |
| valuation.csv / valuation.md | 全部公司的五项估值和红旗；整体分布 |
| rates.json | 10年期美债利率 |
| run_meta.json | 本次运行的状态 |

每周结果另存一份到 `data/archive/日期/`，不覆盖旧结果。

## 数据来源

- 成分股：[datasets/s-and-p-500-companies](https://github.com/datasets/s-and-p-500-companies)（含 SEC 公司编号和 GICS 细分行业）
- 财报和申报历史：[SEC EDGAR 官方接口](https://www.sec.gov/edgar/sec-api-documentation)
- 股价：Yahoo 日线。股价只用来算市值和企业价值，原始行情和收盘价都不写进仓库
- 10年期美债利率：美国财政部官网；取不到再用 FRED 或 Yahoo ^TNX
- 股权风险溢价、行业风险系数：Damodaran（NYU）定期公布的数据
- 物价：美国劳工统计局 CPI
- 同规模公司的增长分布：Mauboussin & Callahan《The Base Rate Book》（Credit Suisse，2016）里公开的统计
