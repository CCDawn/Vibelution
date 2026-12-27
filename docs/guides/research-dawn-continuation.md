# Dawn 跨轮调度

msa2 的 `vibelution-dawn-director.timer` 使用 `scripts/research_dawn_continuation.py`。每次只推进一轮的一个安全步骤。旧的单批次脚本只作历史留档。R1 负责轮次、审批和实验状态，DawnControl 负责暂停、人工接管和唯一在途任务。原有结果回收服务继续消费已签发的双卡回收票。调度器不会为了交接去重跑结果回收、签发费用、批准训练或发布模型。

## 启用与观测

在安装目录用服务的 Python 执行 `python -B scripts/research_dawn_continuation.py --root "$R" --team "$L"`。R 是运行目录，L 是 Dawn 的 research_r3 数据目录。默认只预览。在专用服务中增加 `--execute` 才允许写回。另加 `--adapter-pin` 才使用现有平台的原生方向复核服务。该值为受信安装的 dispatch/semantic_review.py 和 dawn-p0/sessions/bridge.py 字节按此顺序拼接的 SHA-256。更新适配器后复查代码与接口，再更新固定值。保持生产环境与测试目录分离，禁止把测试回执拷贝到正式目录。

每次执行读取当前控制版本、R1、automation.json、active-return.json 及该轮的结轮回执。父轮、知识、评审身份、实验包、测量和判定需要相互对应。状态在 `dispatch/continuation-status.json`，带摘要的不可变提案、预检和派发回执保存在 `dispatch/continuation/`。调用失败时用 `journalctl --user -u vibelution-dawn-director.service` 核对当次日志，上次成功状态不能证明新一轮已完成。

* `external_owner` 表示后继轮已由其他协调器登记，保留原写入者。忙、暂停、缺票或控制版本过期时不接管。
* `main` 且独立评审通过时，校验两轮的证据绑定和修订稿，用父轮唯一键登记草案，持有原有 worker 锁时原子更新交接指针。中断后按同一个幂等键恢复。
* `joint_hold` 且完整性通过时只利用冻结结果按成对样本复算，比较换名、截断、共同失败与共同偏移，形成待证伪问题。计数错误或证据不完整时停止。配置受信适配器后，沿知识摘要追溯最近三轮，调用团队负责人和独立复核；同一组输入复用请求与回执。新方向为 `direction_ready` 或 `held_after_review`，只供新一轮立项。原批次的 `record_only` 不产生执行授权。
* `waiting_approval` 和 `waiting_release_review` 分别等待实验规格审批和同一轮次、修订、执行包的独立复核。任何修改都需要重新核对。不得伪造回执补齐。

## 已准入任务

轮次必须是协调器已登记的草案，经过 R1 审批进入 ready，且只有唯一一项非拒绝实验。由审批方核对完整规格。字段为 operation、parent、proposal、measurement、executionAuthorized、training、rental、promote。前两项摘要分别来自提案规范 JSON 和测量文件。执行须明确获准，后三项均为 false。前两种执行器沿用以上字段。第三种使用独立、固定的诊断规格。

1. `dawn-frozen-pairs-v1` 使用已批准的规格摘要作为本地复算发布标识。成功后只送独立评审，评审与结论由原科研流程处理。
2. `dawn-r4-frozen-v1` 还必须提供 release 字段，与下一轮 release.json 的原始摘要一致。按 protocol.json 中的 round 和 previous 找唯一批次。独立复核后，核验每个文件，使用 DawnControl 占用，再通知预先由操作者安装的 `vibelution-dawn-job-<release摘要>.service`。服务缺失时停在 `waiting_registered_worker`。不解释模型给出的命令。接收方只消费对应 issued 回执，启动前再次验证控制版本、active、批次、资源许可和输入摘要，沿用原结果回收、落账及 finish 流程。submitted 只表示系统服务已收到启动请求。出现 reconcile 时应核对实际服务日志和产物，禁止不查现场而重发。

3. `dawn-binding-frozen-v1` 仅处理已登记训练轮次在联合暂停后获得独立同意的 `diagnose/step-binding`。安装者须显式提供 `--binding-pin`。仅限现有计算节点的空闲 1 号卡，保留原生显卡锁，无租卡、训练或晋级权限。程序来自受信部署，研究记录和模型文本不能指定命令。

## 冻结绑定诊断

部署时将已核验的 loader.inc、wcore.py、integrated.inc 和 transport.py 放入服务脚本旁的私有 binding-assets 目录。固定值为各文件名到原始字节 SHA-256 的映射，加上 adapter 对应 research_dawn_frozen.py 摘要，按 dawn_continuation.canonical 序列化后取 SHA-256。换版本需复核并重新固定。不要把节点连接配置提交进仓库。

调度器从两份原始结果重算全部答案及初始归属与末行正确的交集，核对逐题轨迹、知识回执及两份计数复核。缺失、冲突或父轮变化时停止。新题按等价结构隔离，24 簇各两种换名，每题分别进行原型、关键交换和无关交换。模型仅接收题面。按簇做双侧符号翻转检验，主判据和局限随实验包固化。四选一读出不能证明自由生成或持续思考能力。

建轮、封包审查、执行分次唤醒。方向同意不能替代封包复核。仅在复核确认 diagnose、控制版本有效、R1 规格独立批准、资源空闲时签发。binding-issued 先于远端调用，binding-result 保存结果摘要，原始结果在新轮目录的 result.json。回执不确定时停在 reconcile，先核对远端 binding-轮次号目录和本地账本，禁止重发。成功后提交 awaiting_review，复算统计并核对签发程序，登记只含摘要和长度的实验包。交接移至该轮 review_ready，尚未产生下一轮和知识条目，结果仍须科研复核。撤销新增入口时先确认无在途执行，再移除 binding-pin，保留工作台及历史回执。

## 安全回退

恢复前确认没有正在进行的审核或派发。移除本次 director 的服务覆盖文件并重新加载用户单元，保留原始服务、科研账本、活动租约、知识回执、待决派发记录。不要清空数据库或重置控制版本。测试只使用独立临时目录和独立控制库，覆盖真实 R1 交接、重入、故障、人工暂停及改包拒绝。

## 一次性优先诊断

当旧返回票与新归档轮不一致时，不能修改旧票冒充一次新回传。单独获得成对诊断授权后，先核对父轮为已验收、知识可回读、控制已释放且没有其它接手者。用控制器 guide 和准确的 expectedRevision 更新为 research_dawn_decisive.GUIDANCE，再由操作者固定私有 dispatch/priority.json 的 SHA-256，通过 --priority-pin 与两个原有固定值一起传入。请求只含 operation（dawn-decisive-v1）、parent（已完成轮号）、batch（父目录名）、knowledge（正式条目号）、evidence（签收文件摘要）、revision（guide 后版本）。禁止从提案自动产生授权。新票仅适配 r202c 至 r202e 三轮样本布局，验证最近三轮签收、原始包和排除题目。新轮出现、控制意图改变、审查拒绝、存在并发任务或 GPU 忙时不发放。撤销时取消该启动参数并通过控制器更改指引，已发出的任务须按原回执核对。

与冻结诊断共用登记、独立方案复核、占用、去重和归档。一次签发包含两个子实验，先测 32 个独立新簇的正确态和错态，用明文与长记忆读出两路对照，不给工作进程测试标签。再用互斥 8 题训练首拍后的临时副本与逐题向量，最多 384 步。记录各次全量检查的原始分数、梯度范数和冻结核验，不保存诊断权重。measurement.json 给出逐项配对差、精确检验、拟合曲线及末两次是否全部答对。仅说明指定四选一读出下的状态利用和样本记忆能力。不得因小样本拟合或一次读出失败直接晋级、停掉正式路线或推断结构不可能学会。

独立审查使用完整目标。交接页继续保留 500 字限制，内部审查从只读账本再次投影，并要求两次紧凑投影与在线接口一致、前后轮与时间戳不变、完整目标逐字匹配授权方案。完整投影仍有截断或其它告警时停止，不编辑原始草案。

若且仅若两方原审查返回 return_main 且原因为 new_evidence_required，可额外提交一次从前轮签收原始回答复算出的第六步明示状态证据。排除无完整排列的行，列明覆盖率。原审查保留不动，补证绑定原始结果、题集、审查轮次和实验包，仍由两方独立判断并走原准入。其它否决与补审未通过均停止。

若事后观察仍未满足新证据要求，调度器不能自己放行。另行独立审批的无更新验线与正式包复审均已有完整回执时，可核对控制器独立决定、验线文件摘要及两位评审在原会话中对临时拟合步数的明确许可。缺任何一项均不发放。不签发新权限，不修改旧裁定。

成对诊断结轮后，如果控制版本仍为该轮释放时的版本、未绑定后继、知识条目和签收材料均与原请求一致，且归档和科研裁定都要求停判，则返回 hold / record_only。此时不查询更早的回传票。控制指引变化或另有后继时恢复正常分流，签收冲突时不得继续执行。

训练副本已签收但未晋级时，调度器仍可把过期回传票收敛为 `hold / record_only`。要求 `post-result.json` 为 `executedTraining=true`、`training=false`、`promote=false`、`followup=null`、`action=hold`，`resolution.json` 关闭训练、晋级和自动启动，已认证的 `signoff.json` 为 `modelsUpdated=true`、`baseUpdated=false`、`promote=false`，且 `evidence_receipt.json` 外层 `promote=false`。`fit-check.json` 及其 `fit0-branch.pt`、`fit1-branch.pt` 摘要须同时匹配签收 pins 与验包，`checkpoints` 仅接受 `[fit0摘要, fit1摘要]` 固定有序的两个不同 64 位小写 SHA256。外层伪标、未签收、缺失、错配、倒序、重复、对象或文件名均拒绝。该路径复用签收哈希绑定，不重读检查点文件，只返回停判，不签发任务、不启动执行器、不放宽审批。原有零训练记录语义不变。

## 签收草案的冻结评测

用同一套 Dawn 环境在单独的低优先级定时服务中运行
`python -B -P scripts/research_dawn_draft.py --root <研究根> --team <research_r3目录> --recipe <只读模板包> --pin <包的SHA256>`。
默认只读，只有定时服务加 `--execute`。与 director 共用交接证明、账本、控制器和短期互斥锁，审核、远端查询和推理不占 director 锁。
已登记的首个模板为 interrupt-resume-flag。包中 parent、batch、child、revision、handoff、follow 绑定精确交接，adapter、delivery、transport、remote 绑定已安装的审核和执行适配器，base、weights 和 cases 来自冻结的 r202t 评测程序、签名和分组题库。模板程序和权重另有代码内摘要，不能让提案传入命令。其他实验结构仍待审核，不能套用这个模板。

草案保持 autoLaunch=false。计划来自已签收的研究问题、证伪条件和固定评测设计。两位团队成员分别在空白会话判断同一发布摘要，检查实际平台回执、模型用量、消息和身份，不能用文件投票代替。任一拒绝保留 hold.json，不重复投票。审核之后再核对控制版本、父轮签收、空卡、精确实验单和独立批准。远端再次独占锁卡，无训练、租赁或晋级。
issued.json 在发送之前落盘，launch.json 记录实际远端进程。缺启动回执进入 reconcile，核查远端原目录，禁止删除标记重发。重启只续收已确认的任务。退出非零、暂停、版本变化或证据冲突均停止推进。验收看原始输出、冻结签名、离线成对重算、账本 awaiting_review 与交接 review_ready。结果通过准入不代表假说成立，后续结论仍需独立复核。

r202u 修订 2 保留原题单摘要，把待办位和最近读出存入 WorkingState。原任务的真实 EOS 清位，旧停止头不负责判断已答。执行端使用盲题，在同一次输出前选择当前或已存向量。已答强制读出对照专门检查门控贡献。已用题库只支持诊断。拒绝的发布包原样留存，只有实质修订后的新摘要可重新送审，不能复用旧票。

## 实验回收与改案

Dawn 调度器识别已回收的冻结评测和审核退回的草案。无执行参数时只预览。正常定时运行将相同的状态写到已有的 `dispatch/continuation-status.json`，无须另建队列。暂停、活动轮次和原有 binding 回执优先。调度期间交接或控制版本改变则返回 `superseded`，下一次重新读取。

| 状态和 nextAction | 科研团队下一步 |
| --- | --- |
| revision_required / revise_plan | 查看本批次 revision-request.json，每条异议按审核角色和回执摘要定位。逐条修改后生成新发布摘要，重新双审。 |
| awaiting_review / independent_review | 核对实验原始输出、冻结签名、对照和独立复算。 |
| awaiting_review / resolve_review | 处理事后审核中的异议。 |
| awaiting_review / record_knowledge | 两份事后意见已齐，补充与复核材料绑定的知识回执。 |
| awaiting_review / record_review | 复核材料与知识回执已齐，由科研流程正式记账。 |
| review_conflict / check_receipts | 核对证据来源与当前轮次，禁止依赖冲突状态继续发车。 |

对新冻结评测，先从私有包索引定位本轮数据，校验账本、发布清单和回收证据。独立核验目录按批次代号定位到 reviews/代号-science。核对结果、题单、独立统计、两个不同会话的请求与回复以及知识回执的摘要。统计包含对照，不因主分相同而忽略截断或误触差异。对照失败时，no_natural_completion 表示无插话基线全部截断，不能由此否定机制。材料齐备只表示可以接手记账，界面状态不批准实验、不晋级、也不替代科学判断。

首次送审和改案重审共用同一套会话回执核验，分别保留自己的请求、角色和审核结论。一次检查内直接使用已核验的异议，不跨请求缓存。交接前重新核对原始回执，发生变化时停止写入。已冻结的执行包仍绑定原协调器摘要，不能用新版脚本替换已签收的程序。

新退回工作单写在原待审包内，与 hold.json 一同保留。审核理由只作为待处理文本，不作为命令。旧退回材料可用 research_dawn_feedback.revision_request 只读还原。归档目录不参与当前轮次匹配。缺失必要回执或存在歧义时不生成可执行授权。

若科研团队已经正式记账并接出草案，调度器还会核对已完成父轮、同一项目、知识条目和新草案的创建身份。匹配时显示 waiting_review / review_plan，执行仍由该轮的负责人控制。不同冻结协议沿用相同的发布清单和回收索引时，只核对交付文件，标注 package_only，不复用上一轮的评分规则。运行中的任务仍优先显示 busy。

## 复核与跨轮接续

在现有 continuation 定时入口传入 `--loop-pin` 和策略文件原始字节的 SHA-256，可独立运行一次复核。默认只预览。只有加上 `--execute` 才调用团队会话并写回执。此模式与其他执行器参数互斥，不能发车，也不修改训练、租赁和晋级权限。使用同一个科研团队和经核准的私有目录，避免与人工交接并行写入。切换前先在副本上预览并核实唯一写者。

策略位于 `dispatch/loop-policy.json`，部署者固定以下字段。模型输出不能改策略。

* `adapter` 和 `delivery` 沿用既有审查适配器组合摘要和会话投递模块摘要。`agents` 的 author、lead、review 分别绑定团队证据核验人、负责人、独立复核人的不同账号。会话响应要匹配请求、模型、轮次和材料摘要。
* `protocols` 按 operation 映射到 weights、metrics、budget 三个非空字符串。登记权重摘要和实际冻结的指标、额度。样本取 questions.json 摘要，方法取冻结方案。复算支持下述配对诊断、interrupt-resume-flag 和带完整协议、程序、参照件的 natural-end。后者检查 12 题、108 次生成、零读出对照及各档 EOS。不能将延长生成后的结束当作能力提升。
* `history` 是历史补录数组，每项有 round、status、plan。plan 包含 operation、method、weights、sample、metrics、budget、question、falsifier。项目内同协议已索引的历史包自动参与，未入索引的旧实验需补录。标题、问题或判负措辞变化不构成新实验。指纹只能发现规范化后相同的干预，近义改写和科学信息增益仍由两人审核。

两种配对诊断均固定 16 组。paired-recurrent-depth 核对首答、末答和完整回答的一致性，按冻结标准比较自然步数与增加步数的逐题得失。paired-order-control 还要找到已签收的前轮，复算原结果，逐组核对题目、原始标签、权重和参照来源。两种协议只读取数据和核对文件摘要，不执行包内评分代码。输出 descriptive_only，只记胜、负和净差，不触发晋级。变更协议或评分程序后须另行核验，不能套用这两种规则。

同一轮改案只遍历一次已有方案，保留每个指纹首次出现的轮次。被退回的新方法也计入当轮查重。准备写入前重新读取历史，审核期间新增的重复实验仍会被拦截。相同请求已有最终回执时，核对控制状态、策略和证据后直接返回，不再遍历实验历史或重复送审。

当前轮次与旧交接票据不一致时，只展示已有证据能支持的进度。若读取审核意见期间控制状态、交接记录或票据发生变化，本次结果作废，下一次重新读取。

审核退回时只认当前未发出的唯一批次。逐项回应异议，重复方案直接退回，修订后重新送两个独立会话。最多三次，遇安全否决立即停止。每次材料与回执保存在 `dispatch/loop/<ticket>/`。plan_reviewed 对应 reviewed-plan.json，原 hold 不变，后续执行包必须重新冻结并通过原有准入。

回收后先复算。缺独立证据时可先进行双人测量复核，awaiting_recount 仍须等科研侧独立复算和正式知识回执。result_hold 禁止凭后到的入库记录越过否决。已有完整双审、交叉计数、知识签收时直接复用。负结果只记录测量。写账使用原乐观版本和幂等键，恢复时不接管他人的半成品。已记账的父轮可直接形成下一轮草案，交接指针已更新时不再创建。loop-status.json 仅报告复核状态，不能用作执行许可证。

团队工作台在讨论等视图通过 handoff 展示阶段、回收路数、轮次和交接时间。打开科研页后改由 workflow 刷新完整账本。已绑定且前台可见时约每七秒刷新，未绑定时降低频率。路数不表示单题或训练步进度。
