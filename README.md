# 外贸新闻猎手

把全球货物贸易新闻整理成中文早报。适合做进出口的业务人员，用于跟踪关税、海关、产品召回、港口和跨境供应变化。

**v1.0.0-beta.1 · 公开测试版**　[下载 Skill 压缩包](https://github.com/zhanghongsheng5288-ux/foreign-trade-news-hunter/releases/download/v1.0.0-beta.1/foreign-trade-news-hunter-v1.0.0-beta.1.zip) · [安装与排查](references/runtime-operations.md) · [市场清单](references/markets.md) · [MIT 许可证](LICENSE)

## 第一次用

把下载的 ZIP 交给 Codex，发送下面这句话。

> 请检查并安装压缩包里的 foreign-trade-news-hunter 技能，保留已有版本。运行离线自检。先不要开定时任务或调用付费服务。

安装后在新对话中试试。

> 用 $foreign-trade-news-hunter 查北京时间昨天的全球外贸新闻。先讲重点，再按地区整理。每条给出原文链接，区分已经发生的事和可能影响。最后列出没查完整的市场及原因。

## 它做了哪些工作

1. 采集器读取公开目录和订阅，按北京时间筛选。默认覆盖 [56 个重点市场](references/markets.md)，配置了 125 条当地采集规则和 15 个机构订阅。多个入口可能属于同一家机构。
2. 采集器尝试读取具体文章、公告文件或官方数据。无准确时刻的条目保留当地日期。只有订阅标题、链接或摘要的记录单列待核。
3. 联网助手依照 [SKILL.md](SKILL.md) 补查缺口，核对原文和适用条件，合并同一事件，编写中文早报。**只运行 Python 会得到候选初稿和核查记录。**

## 在命令行试用

在解压后的技能目录运行。需要 Python 3.9 或更新版本及系统时区数据，推荐 Python 3.11 以上。Windows 可将 `python3` 换为 `py -3`。缺少时区数据时在当前环境安装 `tzdata`。

```sh
# 不联网，检查文件和来源配置
python3 -B scripts/run_news.py --check

# 联网读取公开来源，默认查北京时间昨天
python3 -B scripts/run_news.py

# 单独回查一个已结束的日期
python3 -B scripts/run_news.py --day 2026-12-02 --market-scan-only

# 离线运行全部回归测试
python3 -B -m unittest discover -s scripts -p "test_*.py"
```

结果默认保存在主目录里的 `外贸新闻猎手/06_运行状态`。`采集初稿` 下有 Markdown 和逐市场 JSON。常规运行保留同日已有初稿，重新采集时请用 `--output` 指向另一个空目录。

| 看到的状态 | 怎么理解 |
| --- | --- |
| `verified` | 至少读到一条原文，业务事实仍需复核 |
| `candidate` | 仅发现订阅线索，原文仍待核 |
| `checked_no_match` | 在本次已检查的范围内没发现匹配项 |
| `incomplete` 或 `failed` | 查看具体来源、日期、网络或解析错误 |

`has_gaps` 会单独标出仍有缺口的市场。市场单查返回 3 时仍有可用记录，返回 1 时没有市场完成核查。详细规则见[运行说明](references/runtime-operations.md)。

## 使用范围

- 每个市场的发布频率不同。目录过旧、访问限制、网络变化或扫描件都可能造成遗漏。用历史日期查到原文，只能证明该日期的采集通路可用。
- 文本 PDF 可选 Poppler 或 `pypdf`。扫描件需要 `pdftoppm`、Tesseract 和英文语言包。重要条款和金额应打开原件复核。
- 默认不调用付费模型。可选的 `--deepseek` 需要自己的环境变量 `DEEPSEEK_API_KEY`，会向服务商发送公开查询、链接或标题，可能计费。具体功能取决于账号和接口可用性。请勿提交密钥、工作目录、客户资料或运行日志。
- 安装不会设置自动推送。需要定时运行时请在自己的环境中另行设置，并核对实际交付结果。

## 参与改进

新增来源时请附市场、公开目录、至少两个发布日期、对应原文和可复现的核验步骤。先跑离线测试，遇到验证页请保留缺口。提交问题时只提供脱敏后的错误和公开链接。

[MIT 许可](LICENSE)适用于本项目的代码和说明。新闻、公告、商标和第三方网站内容的权利归各自权利人。本仓库不分发采集的新闻正文。
