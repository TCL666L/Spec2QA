# Spec2QA V2.5 飞书配置

Spec2QA 通过飞书企业自建应用接入。服务从 Windows 主动建立长连接，Web 服务可继续监听本机 `127.0.0.1`。平台会为实际提交成功的 `.docx` 和 `.xlsx` 发送飞书附件，手机端可以直接打开。

## 创建和发布应用

1. 登录 [飞书开发者后台](https://open.feishu.cn/app)，创建企业自建应用。打开「应用能力」并添加「机器人」。开发者应属于目标租户，必要时请管理员批准应用发布。
2. 在「开发配置 → 权限管理」按下面的用途授予最小权限。

   | 权限 | 用途 |
   | --- | --- |
   | `im:message.p2p_msg:readonly` | 接收发给机器人的单聊消息。 |
   | `im:message:send_as_bot` | 以机器人身份回复文本及文件。 |
   | `im:resource:upload` | 上传 Word 和 Excel 附件。若租户界面仅提供兼容项，可用 `im:resource`。 |
   | `im:message.group_at_msg:readonly` | 可选，接收群中明确 @ 机器人的消息。 |

3. 从「凭证与基础信息」将 App ID 和 App Secret 只写入项目根目录的 `.env`。设置 `FEISHU_ENABLED=true` 后启动 Spec2QA，打开 [本地平台接入页](http://127.0.0.1:5173/#integrations)。即使允许名单暂时为空，服务也会尝试建立长连接，便于在开发者后台保存订阅。
4. 打开应用的「事件与回调 → 事件配置」，订阅方式选「使用长连接接收事件」，添加「接收消息」事件 `im.message.receive_v1`。保持本地服务运行。消息接入只需事件订阅。
5. 在「版本管理与发布」创建应用版本，将可用范围限制在个人或专用测试成员，按租户要求审批并发布。用可用范围内的测试账号查找机器人并开启单聊。群聊测试可把机器人邀请到专用测试群。保存权限和订阅变更后需再次发布版本。

有关权限与事件的数据结构见 [飞书消息概览](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1) 和 [文件上传](https://open.feishu.cn/document/server-docs/im-v1/file/create)。

## 本地配置与允许名单

```dotenv
FEISHU_ENABLED=true
FEISHU_APP_ID=
FEISHU_APP_SECRET=
FEISHU_BOT_NAME=Spec2QA
FEISHU_ALLOWED_OPEN_IDS=
FEISHU_ALLOWED_CHAT_IDS=
FEISHU_DEMO_KNOWLEDGE_BASE_ID=
FEISHU_MAX_CONCURRENT=1
FEISHU_USER_HOURLY_LIMIT=5
FEISHU_HOURLY_LIMIT=20
```

- `FEISHU_ALLOWED_OPEN_IDS` 以逗号分隔填写本应用的用户 `open_id`。允许名单为空时，单聊不进入任务系统。可以从开发者后台当前应用的接收事件中读取 `event.sender.sender_id.open_id`。
- `FEISHU_ALLOWED_CHAT_IDS` 选填，使用接收事件中的 `event.message.chat_id` 并用逗号分隔。群聊须同时 AT 当前机器人。配置了用户名单时，群内发件人也须属于用户名单。机器人消息、普通群消息和其他私聊不会创建任务。
- `FEISHU_DEMO_KNOWLEDGE_BASE_ID` 选填，在 Spec2QA 中先创建只含公开演示资料的知识库，再填其 UUID。可以通过本机 OpenAPI 的 `GET /api/knowledge-bases` 查看。机器人仅会把此 UUID 传给 TaskRunner。
- `FEISHU_MAX_CONCURRENT` 可设为 1–2，默认 1。`FEISHU_USER_HOURLY_LIMIT` 可设为 1–200，默认 5。`FEISHU_HOURLY_LIMIT` 可设为 1–500，默认 20。后两项分别限制每位用户和全平台在滚动 1 小时内接收的任务数，个人额度在本机 `.env` 中调整。
- `.env` 的变更在服务重启后生效。实际密钥、用户 ID、会话 ID、访问凭证和事件原始报文应留在本机。

## 群历史权限

1. 打开「开发配置 → 权限管理」，开通「获取单聊、群组消息」`im:message:readonly`。已有 `im:message` 或兼容的历史读取权限时可沿用。再开通「获取群组中所有消息」`im:message.group_msg` 和「接收群聊中 @ 机器人消息事件」`im:message.group_at_msg:readonly`。保留原有机器人发信及文件上传权限。
2. 保持 `im.message.receive_v1` 使用长连接，创建并发布新版本。把机器人邀请进只含虚构业务资料的专用测试群。
3. 由个人允许名单中的账号在该群 @ 机器人。若还没有群 ID，可在开发者后台查看该次「接收消息」的事件日志，从 `event.message.chat_id` 复制群 ID，仅填入本机 `FEISHU_ALLOWED_CHAT_IDS` 并重启。再次 @ 机器人发送「整理今天群消息」，平台接入页会记录该会话是群聊。Web 功能只读取已配置且经真实群事件验证的会话。
4. 向测试群发几条纯文本，比如「需求：DemoShop 密码长度为 6 到 12 字符，含端点」「Bug：错误凭证反馈曾缺失，待按需求复现」「待办：示例测试员甲在周五核对登录边界」「测试进度：边界场景已列入用例设计」。整理结果按北京时间显示，时间窗口以 UTC 保存。群成员应知晓获授权的历史文本将送至当前模型服务进行整理。
5. 在 Web「平台接入 → 飞书群消息」选择授权群和时间范围。浏览原文后勾选需求或 Bug 并填授权测试网址。生成测试用例后，仍需在「AI 自动化测试」中核对并确认计划才能执行。可在转换时选择自动回传，也可由同一群内的允许用户 @ 机器人发送「获取测试报告」。

开发者后台找不到事件时，可临时停止本机 Spec2QA 服务，执行 `.\.venv\Scripts\python.exe -E -X utf8 .\scripts\feishu_group_pair.py`。在专用测试群真实 @ 机器人并发送脚本给出的本次普通文本。脚本只接受个人允许名单内用户发出的精确配对消息，直接更新本机群允许名单，完成或超时后关闭连接。随后重新运行 `start.ps1 -SkipInstall`，再 @ 机器人发整理指令。

机器人历史接口以应用身份调用，最多读取五页、保留 120 条文本，每条最多 500 字符。忽略机器人、撤回和非文本消息；普通话题群历史只读接口给出的主题根消息。自定义窗口最长 31 天，预设时间按北京时间解释，同一平台的Web和群任务复用原有额度。已授权群的报告只发回原群。群快照、任务与报告写入本机 SQLite；不要打包数据库或真实群聊内容。权限不足时在任务错误中显示飞书错误码和需核对的权限。

官方依据见 [获取会话历史消息](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/list) 和 [飞书群 @ 消息权限说明](https://open.feishu.cn/document/develop-robots/add-bot-to-external-group?lang=zh-CN)。

如果无法从事件查看个人 `open_id`，先停止 Spec2QA，然后在项目根目录运行以下一次性配对脚本。按终端提示单聊机器人，手动输入本次随机文本，或用 `Ctrl+Shift+V` 粘贴为纯文本。脚本只匹配这条私聊，不会回复消息、执行任务或访问通讯录。把生成的 `.cache/feishu-allowlist.local` 中的 `FEISHU_ALLOWED_OPEN_IDS` 行复制到 `.env`，然后重新启动 Spec2QA。

```powershell
& .\.venv\Scripts\python.exe -E -X utf8 scripts/feishu_pair.py
```

## 客户端验收

1. [平台接入页](http://127.0.0.1:5173/#integrations) 显示已连接后，向机器人单聊发送 `/对话 用一句话说明为什么行动清单需要负责人。`，核对接收确认及模型答复。
2. 发送 `/办公 会议记录：决定周五开放试点。示例成员甲周四准备培训材料。示例成员乙周三整理名单。请生成 Word 会议纪要和 Excel 行动清单，记录两项任务、负责人和期限。`。核对飞书收到两份可打开的附件。命令后的任务也可另起一行。
3. 从平台页面的最近任务进入工作台，核对任务 ID、飞书来源、执行日志、附件发送和最终结果。再从「任务历史」回看。
4. 用有权发消息但不在允许名单内的测试账号发送无敏感内容，或在专用测试群中发送未 @ 机器人的普通文本，确认无任务创建。若开发者后台支持重投事件，可重投相同 `message_id` 核对仍只有一条任务。只能发新消息时，新消息有不同 ID，属于另一任务。
5. 未配置演示知识库时，发送 `/知识库 测试演示文件` 应收到范围配置提示。配置后可用 `/知识库` 查询指定库。`/办公` 始终适用现有智能任务，普通文本默认对话，明显的会议记录或文件请求也会走智能任务。
6. 重启服务并确认长连接恢复、历史任务仍可回看。关停时尚未完成的发送会标为中断，已生成的文件留在对应历史任务内。

长连接正常但手机没有回复时，检查应用是否已发布到测试账号，是否订阅了接收消息事件、发件人是否在允许名单，以及 Web 页的发送状态。附件失败时核对上传权限。钉钉仍显示待接入。
