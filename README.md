# Spec2QA V2.6.1

Spec2QA 是我独立设计与开发的 AI 自动化测试与质量评测平台，面向软件测试、测试开发和 AI 测试场景。项目从需求澄清和网页观察出发，生成可回溯的测试用例，经人工确认执行 Playwright 测试，记录真实断言和缺陷证据，再通过双重评测衡量软件质量与 Agent 表现。

个人实现聚焦测试工作台、多智能体职责分配、用例版本与执行确认、断言和截图取证、双重评测指标、RAG 引用以及飞书任务回传。图编排、模型接入、网页工具、向量索引和平台通信使用成熟开源框架与 SDK。实现来源和适配范围见 [第三方声明](THIRD_PARTY_NOTICES.md)。

![Spec2QA V2.5 工作台](docs/images/workbench.png)

## 功能演示

### 1. 用例生成与人工审核

![用例步骤、预期结果与需求引用](docs/images/case-review.png)

### 2. 浏览器执行与缺陷证据

DemoShop缺陷版中，正确登录后预期进入商品搜索页（/products），实际跳转至购物车（/cart），URL断言失败。

![Playwright记录的登录跳转断言](docs/images/run-evidence.png)

### 3. 飞书报告回传

另一次密码边界用例执行通过后，飞书机器人回传了Word测试报告和Excel测试明细。

![飞书机器人回传两份测试附件](docs/images/feishu-report.png)

[查看更多截图：需求追溯、用例评审与Agent评测](docs/SHOWCASE.md)

## 核心功能

| 能力 | 可以做什么 |
| --- | --- |
| 测试设计 | 输入自然语言、上传需求文档或选用知识库，获得逐字引用、测试点、正反例、边界用例和评审意见。 |
| Playwright 执行 | 人工确认版本、目标和操作范围后执行受控步骤。保存实际输入、断言、错误、截图及回归差异，可导出 Pytest 脚本和 Office 报告。 |
| 双重质量评测 | 软件侧比较正常版、缺陷版与回归。Agent 侧用冻结样本、确定性规则和独立模型评委核查证据，分开统计执行、质量与未评测状态。 |
| RAG 与智能办公 | 用本地向量检索引用 PDF、DOCX、TXT、MD 或 XLSX。支持公开网页研究、普通对话、Word 和 Excel 交付。 |
| 飞书联动 | 整理已授权群聊的需求、Bug、进度和待办，转换为测试任务。执行仍需在工作台确认，文件可通过飞书回传原群。 |

## 技术架构

~~~mermaid
flowchart LR
    Input["自然语言、文档或授权群消息"] --> Web["React / TypeScript 工作台"]
    Web --> API["FastAPI / SSE"]
    API --> Graph["LangGraph 智能体编排"]
    Graph --> Design["需求分析 → 网页观察 → 用例设计与评审"]
    Graph --> RAG["LangChain + ChromaDB / 本地 Embedding"]
    Design --> Review["人工确认用例、环境及执行范围"]
    Review --> Browser["Playwright 受控执行"]
    Browser --> Quality["软件质量 + Agent 质量"]
    Quality --> Files["SQLite 历史 / Word、Excel / 飞书回传"]
~~~

DeepSeek 或 OpenAI 兼容服务负责模型调用。Browser Use 支持独立网页任务和静态只读观察。Playwright 用于动态观察与验证真实页面行为。运行与构建版本锁定在 `uv.lock` 和 `frontend/package-lock.json`。内部 Python 包继续使用 `agentflow`。

## Windows 启动

准备 Git、`uv`、Python 3.12 或 3.13、Node.js 22.12 及以上的 LTS 版本。在项目根目录运行。

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\start.ps1
~~~

首次运行按照锁文件安装 Python 和前端依赖，构建前端并安装独立 Chromium，同时从 `.env.example` 创建本地 `.env`。已经完成安装和前端构建时可加 `-SkipInstall`。按 `Ctrl+C` 停止。

- [测试工作台](http://127.0.0.1:5173/) · [质量评测](http://127.0.0.1:5173/#evaluation) · [平台接入](http://127.0.0.1:5173/#integrations)
- [API 健康检查](http://127.0.0.1:8000/api/health) · [OpenAPI](http://127.0.0.1:8000/docs)

### 环境变量

把实际配置写入本地 `.env`，重启服务后生效。模型和飞书未配置时可浏览工作台和评测数据集。

| 用途 | 配置 |
| --- | --- |
| 模型 | 默认使用 `LLM_PROVIDER=deepseek`。填入 `DEEPSEEK_API_KEY`，需要时配置 `DEEPSEEK_BASE_URL` 和 `DEEPSEEK_MODEL`。兼容服务使用 `COMPATIBLE_*`。 |
| 网页范围 | `BROWSER_ALLOWED_DOMAINS` 配置授权公网域名。`QA_FORM_ENDPOINTS` 填测试环境允许提交的精确 HTTPS 表单地址。 |
| 知识库 | `KB_EMBEDDING_PROVIDER=local` 默认使用 CPU BGE-small 中文 ONNX，首次索引下载模型。外部兼容服务见 `KB_EMBEDDING_*`。 |
| 飞书 | `FEISHU_ENABLED`、`FEISHU_APP_ID`、`FEISHU_APP_SECRET` 及个人、群允许名单。群历史须完成群内 @ 验证。 [飞书配置指南](docs/PLATFORM_SETUP.md) |
| 可选搜索 | `GITHUB_API_TOKEN` 提高 GitHub API 额度，`TAVILY_API_KEY` 启用通用搜索。 |

## DemoShop 演示

项目启动后，在另一个终端用锁定环境运行正常版。缺陷版可在第三个终端启动，用于在相同入口路径复跑同一计划。

~~~powershell
.\.venv\Scripts\python.exe -E -X utf8 -m uvicorn demo_shop.app:app --host 127.0.0.1 --port 8765
.\.venv\Scripts\python.exe -E -X utf8 -m uvicorn demo_shop.app:faulty --host 127.0.0.1 --port 8767
~~~

1. 在 **AI 自动化测试** 选择需求驱动，输入 `http://127.0.0.1:8765/login`，上传[公开登录需求](docs/spec2qa-v22-demo/LOGIN_REQUIREMENTS.md)，确认只读观察授权。
2. 核对需求引用、观察证据和用例评审。确认设计版本后生成计划，核对字段和断言。执行时再次确认目标、计划及允许的表单操作。
3. 查看实际断言、截图及失败原因。可将同一计划在缺陷版 `http://127.0.0.1:8767/login` 复跑或回归，并下载报告。

DemoShop 使用公开虚构账号。无需模型也可在正常版跑一条已审阅的公开 Playwright 用例。

~~~powershell
$env:PLAYWRIGHT_BROWSERS_PATH = (Resolve-Path .cache/chromium).Path
$env:SPEC2QA_AUTHORIZED = '1'
$env:SPEC2QA_FORMS = '1'
.\.venv\Scripts\python.exe -E -X utf8 -m pytest -q docs/spec2qa-v22-samples/test_login_playwright.py -k LOGIN-05
~~~

[虚构知识库资料](docs/stage03-demo)

## 已有真实评测

| 验收 | 实际结果 |
| --- | --- |
| V2.6.1 商品页局部验收 | 同一自然语言输入重新生成用例。V2.6 实际执行 3/10，阻塞 7/10。V2.6.1 实际执行 9/11，阻塞 2/11，13 个断言通过。全量结果逐行核对 3/3，无匹配用例验证零商品与可见提示。独立 Chromium 反例检出 3/3 种预设缺陷。 |
| 历史软件对照 | 正常版 7/7 通过，缺陷版 3/7 通过且检出 3/3 类预设缺陷，误报 0/10，回归 4/4。 |
| 历史 Agent 评测 | 原冻结集 22/24，扩展冻结集基线 9/13、优化后 12/13，独立留出 1/3。 |
| 历史飞书闭环 | 重读 7 条消息，保留 4 条原文事项。人工确认后实际执行 1 条 DemoShop 用例，两个断言均通过。 |

V2.6.1 执行率为 81.8%，阻塞率为 18.2%。9 条实际通过包括 6 条商品与搜索用例及 3 条导航链接核对。部分匹配和首尾空格规则缺少依据，相关 2 条用例保留阻塞。独立反例覆盖缺价、交换有明确报价依据的价格及混入不匹配商品。137 条 Pytest 与前端构建通过。

以上为已完成的本地实验。公开目录从空数据库启动，历史私密记录不随发布复制。分母、失败样本及评测偏差见[公开评测记录](docs/evaluation/PUBLIC_RESULTS.md)。本次发布未重新运行大规模模型评测。

## 已知局限

- 运行环境面向 Windows 本机单用户。只测试自有或明确授权的目标。公共 HTTPS 访问、浏览器动作和表单提交均受边界控制。
- 模型生成的用例和计划可能缺字段、定位错误或被预检阻塞。需先核对证据，再确认范围以执行。
- PDF 只支持有文本层的文件。公开演示可用虚构资料。Agent 评分与模型执行使用同系模型，结果不可外推为通用准确率。
- 飞书需要已发布的自建应用、长连接及群历史权限。未获授权的会话不进入整理流程。钉钉入口处于预留状态。

## 开源许可

项目自有部分采用 [Apache-2.0](LICENSE)。Agent Service Toolkit 提供部分模型工厂、LangGraph 与 SSE 服务模式参考和代码适配；GPT Researcher 提供有界检索参考和部分 Tavily 适配来源。Playwright、Browser Use、LangChain、ChromaDB 和飞书官方 SDK 承担相应底层能力。DeepEval、Ragas 和 Promptfoo 用于评测设计参考。版权、使用范围与许可证原件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。


