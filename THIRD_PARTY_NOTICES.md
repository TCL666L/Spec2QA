# 第三方开源声明

Spec2QA 作为独立项目采用 [Apache-2.0](LICENSE) 发布自有贡献。下表及 [许可证原件](docs/licenses/) 保留上游项目的版权、许可证和使用范围。被改编的第三方代码保留其原有许可条件。直接使用框架或 SDK、改编代码和仅参考设计分别说明。

| 上游项目 | 审阅版本或 Commit | 许可证 | 使用方式 |
| --- | --- | --- | --- |
| [Agent Service Toolkit](https://github.com/JoshuaC215/agent-service-toolkit/tree/44b86c6a6ad41b458a9eca192776174da114912b) | `44b86c6a6ad41b458a9eca192776174da114912b` | MIT | 改编 `src/core/llm.py` 的缓存模型工厂、`src/agents/chatbot.py` 的 LangGraph 函数代理、`src/service/service.py` 的 FastAPI 生命周期与 `astream` 到 SSE 的服务模式 |
| [Browser Use](https://github.com/browser-use/browser-use/tree/2cc71890e65056b67fdb29d98bb407749c15bb08) | `0.13.14` / `2cc71890e65056b67fdb29d98bb407749c15bb08` | MIT | Python 运行时依赖。使用 `agent/service.py`、`browser/session.py`、`tools/service.py`、`llm/deepseek/chat.py` 和 `llm/openai/chat.py` |
| [Browser Use Web UI](https://github.com/browser-use/web-ui/tree/e5355a0442da4bfd8d01a638ca4e365b844db863) | `e5355a0442da4bfd8d01a638ca4e365b844db863` | MIT | 参考 `src/webui/components/browser_use_agent_tab.py` 的任务输入、步骤回调与截图呈现 |
| [GPT Researcher](https://github.com/assafelovic/gpt-researcher/tree/972de01cdb27dd5008f165d54cf813189b2a2d2e) | `0.17.0` / `972de01cdb27dd5008f165d54cf813189b2a2d2e` | Apache-2.0 | 阶段 02 参考 `actions/query_processing.py`、`skills/researcher.py`、`skills/writer.py` 的结构化子查询、来源收集和基于证据的报告流程。`agents/retrieval.py` 改编 `retrievers/tavily/tavily_search.py` 的域名过滤与结果提取，改用异步 HTTP 和限量检索。 |
| [钉钉 Stream SDK](https://github.com/open-dingtalk/dingtalk-stream-sdk-python/tree/8d8bb1c630848fee1ae8c7bdd11bc1b78097b611) | `0.24.4b1` / `8d8bb1c630848fee1ae8c7bdd11bc1b78097b611` | MIT | 审阅 `dingtalk_stream/stream.py` 和 `handlers.py`，为后续回调适配预留目录 |
| [飞书 Python SDK](https://github.com/larksuite/oapi-sdk-python/tree/2bff3fbf434a9b6514fc882f7e4bc36ade355bcf) | `1.9.0` / `2bff3fbf434a9b6514fc882f7e4bc36ade355bcf` | MIT | 审阅 `lark_oapi/ws/client.py` 和 `event/dispatcher_handler.py`，为后续事件适配预留目录 |

第三方许可证原件见 [Agent Service Toolkit](docs/licenses/agent-service-toolkit.txt)、[Browser Use](docs/licenses/browser-use.txt) 和 [GPT Researcher](docs/licenses/gpt-researcher.txt)。Word、Excel 使用 [python-docx](https://github.com/python-openxml/python-docx) 1.2.0（MIT）与 [openpyxl](https://foss.heptapod.net/openpyxl/openpyxl) 3.1.5（MIT）生成。运行和构建时的完整依赖版本及源码地址见 `uv.lock` 和 `frontend/package-lock.json`。

## 阶段 03 知识库

| 来源 | 版本及许可证 | 使用情况 |
| --- | --- | --- |
| [Agent Service Toolkit](https://github.com/JoshuaC215/agent-service-toolkit/tree/44b86c6a6ad41b458a9eca192776174da114912b) | `44b86c6a6ad41b458a9eca192776174da114912b`，MIT | 延用模型工厂和 LangGraph。参考 `src/agents/rag_assistant.py` 的证据约束、`src/agents/tools.py` 的 Chroma 接口和 `src/agents/knowledge_base_agent.py` 的检索节点。 |
| [GPT Researcher](https://github.com/assafelovic/gpt-researcher/tree/972de01cdb27dd5008f165d54cf813189b2a2d2e) | `972de01cdb27dd5008f165d54cf813189b2a2d2e`，Apache-2.0 | 参考和适配 `document/langchain_document.py`、`vector_store/vector_store.py` 的 LangChain 文档封装、切分和来源元数据流程。 |
| [LangChain](https://github.com/langchain-ai/langchain) | core 1.9.5、text-splitters 1.1.0、chroma 1.1.0，MIT | 使用 `BaseLoader`、`Document`、`RecursiveCharacterTextSplitter`、`Embeddings` 接口和 `Chroma.similarity_search_with_score`。可选外部 Embedding 使用已有的 `OpenAIEmbeddings`。 |
| [ChromaDB](https://github.com/chroma-core/chroma) | 1.5.5，Apache-2.0 | 在进程内用 `PersistentClient` 保存逐库余弦向量集合，支持按文档删除。 |
| [BGE-small 中文模型](https://huggingface.co/BAAI/bge-small-zh-v1.5) | BAAI 原模型 MIT，ONNX 转换固定在 [Xenova 提交](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781) | 以 ONNX Runtime 1.23.2 和 Tokenizers 0.22.2 在 CPU 上执行 512 维归一化向量编码。权重和缓存按需下载，不打包交付。 |
| [pypdf](https://github.com/py-pdf/pypdf) | 6.16.2，BSD-3-Clause | 加载带文字的 PDF，保留页号。DOCX 和 XLSX 复用已有的 python-docx 与 openpyxl 版本。 |

保存的原件包括 [ChromaDB](docs/licenses/chroma.txt) 和 [LangChain Chroma](docs/licenses/langchain-chroma.txt) 许可证。原文件解析由各格式库完成，应用传入 LangChain 文档并记录页、块或行定位。

## 阶段 04 质量评测

以下项目用于评测设计参考。AgentFlow 使用本地 SQLite 和现有模型工厂实现，未复制这些评测模块的代码，也未增加运行时依赖或注册对应的平台。

| 参考项目 | 许可证 | 参考内容 |
| --- | --- | --- |
| [DeepEval](https://github.com/confident-ai/deepeval) | [Apache-2.0](https://github.com/confident-ai/deepeval/blob/main/LICENSE.md) | 参考 [Golden](https://github.com/confident-ai/deepeval/blob/main/deepeval/dataset/golden.py) 的样本预期与实际输出结构，以及 [G-Eval](https://github.com/confident-ai/deepeval/blob/main/deepeval/metrics/g_eval/g_eval.py) 的独立质量评审。 |
| [RAGAS](https://github.com/vibrantlabsai/ragas) | [Apache-2.0](https://github.com/vibrantlabsai/ragas/blob/main/LICENSE) | 参考 [数据集结构](https://github.com/vibrantlabsai/ragas/blob/main/src/ragas/dataset_schema.py) 及 [Faithfulness](https://github.com/vibrantlabsai/ragas/blob/main/src/ragas/metrics/collections/faithfulness/metric.py) 对逐条陈述和检索证据的支持关系评估。 |
| [LangSmith SDK](https://github.com/langchain-ai/langsmith-sdk) | [MIT](https://github.com/langchain-ai/langsmith-sdk/blob/main/LICENSE) | 参考 [评测运行器](https://github.com/langchain-ai/langsmith-sdk/blob/main/python/langsmith/evaluation/_runner.py) 和 [评测类型](https://docs.langchain.com/langsmith/evaluation-types)，固定数据集，限制并发，保存实验并做同样本对照。 |

## 阶段 05 办公平台

| 来源 | 版本及许可证 | 使用情况 |
| --- | --- | --- |
| [飞书官方 Python SDK](https://github.com/larksuite/oapi-sdk-python/tree/2bff3fbf434a9b6514fc882f7e4bc36ade355bcf) | 本地参考提交 `2bff3fbf434a9b6514fc882f7e4bc36ade355bcf`，运行包 `lark-oapi 1.9.0`，MIT | 阅读 `samples/ws/sample.py`、`samples/channel/echo_bot.py`、`samples/api/im/v1/reply_message_sample.py` 与 `create_file_sample.py`。复用 `FeishuChannel` 的 WebSocket 生命周期、事件解包、原消息回复与文件上传 API。保留 [许可证](docs/licenses/lark-oapi.txt)。 |
| [钉钉官方 Stream SDK](https://github.com/open-dingtalk/dingtalk-stream-sdk-python/tree/8d8bb1c630848fee1ae8c7bdd11bc1b78097b611) | 本地参考提交 `8d8bb1c630848fee1ae8c7bdd11bc1b78097b611`，`0.24.4b1`，MIT | 阅读 SDK 与 [Stream 收消息指南](https://opensource.dingtalk.com/developerpedia/docs/learn/bot/appbot/receive/)，保留后续统一接入入口。 |

本阶段使用飞书 SDK 的内置 Channel 层和消息 API。PyPI 安装解析保留了所有阶段 04 锁定依赖的版本。飞书 Channel 层在官方 SDK 中属于兼容接口，实际锁定版本和本地核对结果见 [飞书官方 SDK 发布页](https://pypi.org/project/lark-oapi/1.9.0/)。

V2.4 继续使用 MIT 许可的 `lark-oapi 1.9.0`，参考本地提交 `2bff3fbf434a9b6514fc882f7e4bc36ade355bcf`，核对安装包的 `api/im/v1/model/list_message_request.py`、`api/im/v1/model/message.py`、`api/im/v1/resource/message.py`。复用 `ListMessageRequest`、`message.alist`、Channel 长连接以及原消息回复和文件上传。权限与分页见 [飞书获取会话历史消息](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/list)。

## Spec2QA V2.1 测试设计

| 来源 | 检出的提交及许可证 | 实际用途 |
| --- | --- | --- |
| [Microsoft Playwright Test Agents](https://github.com/microsoft/playwright/tree/0aa8d818af7c5eb97223bfcebdbf34b10fa8f969/packages/playwright/src/agents) | `0aa8d818af7c5eb97223bfcebdbf34b10fa8f969`，Apache-2.0 | 阅读 Planner、Generator、Healer 的 Agent 定义。借鉴页面观察、逐步设计预期和断言、保留失败原因的分工。 |
| [TestZeus Hercules](https://github.com/test-zeus-ai/testzeus-hercules/tree/22406116576acb09d3ecfaad5f99ba8adfbac188/testzeus_hercules) | `22406116576acb09d3ecfaad5f99ba8adfbac188`，2.2.0，Apache-2.0 | 阅读 `cases/models.py`、`export/python.py`、`export/recording.py`。借鉴结构化步骤、实际定位及证据存档。其 Python 要求为 3.13 至 3.15，Playwright 和 LangGraph 版本也超出现有锁定版本，因此仅参考设计。 |
| [Playwright Python](https://github.com/microsoft/playwright-python/tree/a57627af87f3632c9bafdcd90df160b332a1822b) | `a57627af87f3632c9bafdcd90df160b332a1822b`，Apache-2.0 | 直接使用锁定的 Python 包 1.61.0，接入 Chromium 请求路由，使用独立上下文完成本地页面验收。阅读 `_impl/_assertions.py` 的定位器断言实现。 |
| [Playwright Pytest](https://github.com/microsoft/playwright-pytest/tree/d07eacf565cd234076afb7e036d082d28f93751f) | `d07eacf565cd234076afb7e036d082d28f93751f`，Apache-2.0 | 阅读官方插件的浏览器夹具和产物记录实现。仓库名称是 `playwright-pytest`，PyPI 包名称是 `pytest-playwright`。本项目的验收脚本直接调用 Playwright Python。 |
| [DeepEval](https://github.com/confident-ai/deepeval/tree/aefa74102d0f865919349aff45f8bc67bf97c98b) | `aefa74102d0f865919349aff45f8bc67bf97c98b`，Apache-2.0 | 阅读 `dataset/golden.py`、`metrics/g_eval/g_eval.py`，借鉴可复现评价样本和独立语义评分。 |
| [RAGAS](https://github.com/explodinggradients/ragas/tree/8c63f10d500c44efbf24fdb9e2920de2104c321c) | `8c63f10d500c44efbf24fdb9e2920de2104c321c`，Apache-2.0 | 阅读 `metrics/_faithfulness.py` 的逐条陈述证据核验，借鉴需求与引文配对。 |

本版本沿用上文记录的 Agent Service Toolkit 模型服务、Browser Use Agent 和 DeepSeek 适配器，以及现有 LangGraph、Chroma、SSE 和 SQLite。新增参考仓库作为设计参考，生产代码使用原有依赖锁。Playwright Agent 的分工与运行依赖分别见 [官方文档](https://playwright.dev/docs/test-agents) 和 [Playwright Python 许可证](docs/licenses/playwright-python.txt)。

## Spec2QA V2.2 功能测试执行

V2.2 沿用上表检出的仓库、提交和许可证。Playwright Python 1.61.0 直接用于浏览器上下文隔离、站内导航、Locator 操作、等待、文本与 URL 断言、实际输入读取和截图。请求边界基于 BrowserContext 路由。参考了上游 `playwright/_impl/_assertions.py` 和 [BrowserContext 路由文档](https://playwright.dev/python/docs/api/class-browsercontext#browser-context-route)。

Playwright Test Agents 的 Generator 和 Healer 定义用于对照断言生成与失败诊断的职责。本项目保存原始断言并分步归因。Playwright Pytest 的 `pytest_playwright.py` 提供隔离夹具参考。脚本用现有 Pytest 参数化一条用例，采用已有 Playwright Python 环境。 [官方 Agents 文档](https://playwright.dev/docs/test-agents) · [Playwright Pytest 源码](https://github.com/microsoft/playwright-pytest/blob/d07eacf565cd234076afb7e036d082d28f93751f/pytest-playwright/pytest_playwright/pytest_playwright.py)

TestZeus Hercules 的 `cases/automation.py`、`export/python.py` 和 `export/recording.py` 用于参考结构化定位、受控脚本输出和证据归属。Browser Use 0.13.14 继续服务原浏览器任务和静态只读探索，动态探索使用 Playwright 读取实际渲染结果。本轮保持原依赖锁。 [TestZeus Hercules 源码](https://github.com/test-zeus-ai/testzeus-hercules/tree/22406116576acb09d3ecfaad5f99ba8adfbac188/testzeus_hercules) · [Browser Use 源码](https://github.com/browser-use/browser-use/tree/2cc71890e65056b67fdb29d98bb407749c15bb08)

## Spec2QA V2.3 双重质量评测

| 来源 | 许可证 | 阅读与借鉴 |
| --- | --- | --- |
| DeepEval `aefa74102d0f865919349aff45f8bc67bf97c98b` | Apache-2.0 | `dataset/golden.py` 把实际输出、预期和样本证据持久化，支持独立复评。 |
| Ragas `8c63f10d500c44efbf24fdb9e2920de2104c321c` | Apache-2.0 | `metrics/_faithfulness.py` 对逐条陈述保存判定和理由。 |
| Promptfoo | MIT | 阅读 `src/assertions/llmRubric.ts`。将已产出的观察与独立 rubric 传入评审，分别保存规则结果、评委结果和未完成状态。 [源码](https://github.com/promptfoo/promptfoo/blob/main/src/assertions/llmRubric.ts) · [许可证](https://github.com/promptfoo/promptfoo/blob/main/LICENSE) |

评测沿用已有 DeepSeek、LangGraph、Playwright 与 SQLite。三套框架只作评测设计参考，本轮未引入新运行依赖。
