export type Copy = {
  title: string;
  subtitle: string;
  returnToAgents: string;
  returnToSource: string;
  refresh: string;
  loading: string;
  loadFailed: string;
  knowledgeLoadFailed: string;
  retry: string;
  refreshFailed: string;
  sections: string;
  items: string;
  agentVisible: string;
  runtimeInjected: string;
  sourcePath: string;
  sourceApi: string;
  visibility: string;
  agentVisibility: string;
  usedBy: string;
  summary: string;
  rawContent: string;
  noContent: string;
  sourceOrigin: string;
  searchPlaceholder: string;
  allSections: string;
  noMatches: string;
  yes: string;
  no: string;
  inPrompt: string;
  notInPrompt: string;
  canUse: string;
  manualOnly: string;
  missing: string;
  truncated: string;
  warnings: string;
  generatedAt: string;
  sectionCount: string;
  itemCount: string;
  perceptionMatrix: string;
  whereMemoryWorks: string;
  matrixItems: string;
  matrixPrompt: string;
  conversationMemory: string;
  conversationMemoryHint: string;
  researchMemory: string;
  researchMemoryHint: string;
  selfEvolutionMemory: string;
  selfEvolutionMemoryHint: string;
  supervisedEvolutionMemory: string;
  supervisedEvolutionMemoryHint: string;
  explicitReadMemory: string;
  explicitReadMemoryHint: string;
  filters: string;
  filterAll: string;
  filterPrompt: string;
  filterVisible: string;
  filterManual: string;
  filterMissing: string;
  manageFilters: string;
  manageFilterAll: string;
  manageFilterPrompt: string;
  manageFilterEditable: string;
  manageFilterChanged: string;
  manageFilterMissing: string;
  sourceFilters: string;
  impact: string;
  impactPromptTitle: string;
  impactPromptBody: string;
  impactVisibleTitle: string;
  impactVisibleBody: string;
  impactManualTitle: string;
  impactManualBody: string;
  copySourceSummary: string;
  copySourcePath: string;
  copyRawContentAction: string;
  copyCurrentLink: string;
  copyDone: string;
  copyFailed: string;
  management: string;
  addMemory: string;
  editMemory: string;
  saveMemory: string;
  cancelEdit: string;
  disableMemory: string;
  restoreMemory: string;
  deleteMemory: string;
  titleField: string;
  summaryField: string;
  contentField: string;
  titlePlaceholder: string;
  summaryPlaceholder: string;
  contentPlaceholder: string;
  managementHint: string;
  overridden: string;
  disabledByUser: string;
  userManaged: string;
  mutationDone: string;
  mutationFailed: string;
  overviewView: string;
  personalView: string;
  teamView: string;
  libraryView: string;
  effectiveView: string;
  agentMemoryView: string;
  manageView: string;
  sourcesView: string;
  knowledgeView: string;
  overviewSubtitle: string;
  personalSubtitle: string;
  teamSubtitle: string;
  librarySubtitle: string;
  githubProjectsTitle: string;
  githubProjectsHint: string;
  githubProjectsEmpty: string;
  githubProjectsClonePlaceholder: string;
  githubProjectsClone: string;
  githubProjectsConfirm: string;
  githubProjectsReady: string;
  effectiveSubtitle: string;
  agentMemorySubtitle: string;
  manageSubtitle: string;
  sourcesSubtitle: string;
  knowledgeSubtitle: string;
  privateMemoryLabel: string;
  privateMemoryFileUnit: string;
  privateMemorySwitchAgent: string;
  privateMemoryReadingHint: string;
  privateMemoryIsolationHint: string;
  privateMemoryAllFiles: string;
  agentMemoryAgents: string;
  agentMemoryPrivateFiles: string;
  agentMemoryFormalKnowledge: string;
  agentMemoryPrivateRoot: string;
  agentMemorySelectedAgent: string;
  agentMemorySelectedFile: string;
  agentMemoryNoAgents: string;
  agentMemoryNoPrivateMemory: string;
  agentMemoryNoFileSelected: string;
  agentMemorySelectPrompt: string;
  agentMemoryFormalBases: string;
  browseBack: string;
  memoryCount: string;
  groupHasMemory: string;
  groupNoMemory: string;
  expandGroup: string;
  collapseGroup: string;
  groupChat: string;
  groupResearch: string;
  groupSelfEvolution: string;
  groupSupervised: string;
  groupGeneral: string;
  groupOther: string;
  groupTeamFallback: string;
  groupLibrary: string;
  searchAgents: string;
  searchTeam: string;
  searchLibrary: string;
  browseSelectTeam: string;
  browseSelectLibrary: string;
  healthOverview: string;
  affectedRuntimeMemory: string;
  needsReview: string;
  noIssues: string;
  noRuntimeMemory: string;
  managedMemory: string;
  managedMemoryHint: string;
  disabledOrOverridden: string;
  disabledOrOverriddenHint: string;
  sectionCountHint: string;
  itemCountHint: string;
  agentVisibleHint: string;
  runtimeInjectedHint: string;
  effectiveByChannel: string;
  manageAllMemory: string;
  manageConfigPanel: string;
  manageConfigHint: string;
  manageListHint: string;
  selectedMemory: string;
  selectedKnowledgeDetail: string;
  sourceAudit: string;
  reviewQueue: string;
  reviewQueueHint: string;
  projectMemoryQueue: string;
  projectMemoryQueueHint: string;
  projectMemoryQueuePendingOnly: string;
  projectMemoryQueueAll: string;
  projectMemoryQueueAgent: string;
  projectMemoryQueueLane: string;
  projectMemoryQueueFiles: string;
  projectMemoryQueueCreated: string;
  projectMemoryQueueResolved: string;
  projectMemoryQueueResolutionNote: string;
  projectMemoryQueueEmptyPending: string;
  projectMemoryQueueEmptyAll: string;
  projectMemoryQueueApply: string;
  projectMemoryQueueReject: string;
  projectMemoryQueueConflict: string;
  projectMemoryQueueSupersede: string;
  reviewReason: string;
  auditMemory: string;
  manageMemoryAction: string;
  reasonDisabled: string;
  reasonOverridden: string;
  reasonMissing: string;
  reasonTruncated: string;
  reasonInPrompt: string;
  reasonAgentVisible: string;
  reasonUserManaged: string;
  selectMemory: string;
  selectedCount: string;
  selectAllVisible: string;
  clearSelection: string;
  bulkDisable: string;
  bulkRestore: string;
  bulkActionSkipped: string;
  editPreview: string;
  currentValue: string;
  draftValue: string;
  noDraftChanges: string;
  teamKnowledge: string;
  knowledgeBases: string;
  pendingProposals: string;
  sourceArtifacts: string;
  formalKnowledge: string;
  sourceGovernance: string;
  ownerSourceInbox: string;
  centralSourceRegistry: string;
  centralSources: string;
  ownerScope: string;
  ownerTeam: string;
  ownerAgent: string;
  ownerId: string;
  allSourceStatuses: string;
  pendingSources: string;
  acceptedSources: string;
  rejectedSources: string;
  duplicateSources: string;
  needsMoreContextSources: string;
  linkedKnowledgeSources: string;
  lifecycleReason: string;
  lifecycleReasonPlaceholder: string;
  withdrawLinkedSource: string;
  expireLinkedSource: string;
  restoreLinkedSource: string;
  lifecycleUpdated: string;
  lifecycleReasonRequired: string;
  noLinkedKnowledgeSources: string;
  collectOwnerSource: string;
  originalContent: string;
  originalFilename: string;
  reviewSource: string;
  acceptSource: string;
  markDuplicate: string;
  needsMoreContext: string;
  attachCentralSource: string;
  centralSourceId: string;
  centralPath: string;
  originalPath: string;
  sourceHash: string;
  curationStatus: string;
  dedupeStatus: string;
  reviewedBy: string;
  reviewedAt: string;
  sourceReviewNote: string;
  noInboxSources: string;
  bulkAcceptSources: string;
  bulkRejectSources: string;
  selectVisibleSources: string;
  skippedSources: string;
  noCentralSources: string;
  useActiveKnowledgeOwner: string;
  refinementProposal: string;
  rating: string;
  sourceType: string;
  sourceRef: string;
  sourceCreatedAt: string;
  capturedBy: string;
  evidenceRange: string;
  proposalTitle: string;
  proposalContent: string;
  tags: string;
  submitSource: string;
  submitProposal: string;
  approveProposal: string;
  rejectProposal: string;
  updateRating: string;
  importanceLevel: string;
  confidence: string;
  stability: string;
  reviewPriority: string;
  markingReason: string;
  knowledgeState: string;
  knowledgeRevision: string;
  knowledgeActive: string;
  knowledgeSuperseded: string;
  knowledgeWithdrawn: string;
  knowledgeExpired: string;
  knowledgeSourceWithdrawn: string;
  knowledgeSourceExpired: string;
  knowledgeSourceUnavailable: string;
  knowledgeStateUnknown: string;
  viewKnowledgeBody: string;
  viewOriginalSource: string;
  viewKnowledgeHistory: string;
  proposeKnowledgeRevision: string;
  knowledgeRevisionDialog: string;
  knowledgeBodyDialog: string;
  knowledgeSourceDialog: string;
  knowledgeHistoryDialog: string;
  knowledgeBodyLoading: string;
  knowledgeBodyEmpty: string;
  sourceBodyUnavailable: string;
  knowledgeBodyTrustNotice: string;
  knowledgeSourceSelector: string;
  knowledgeHistoryEmpty: string;
  knowledgeHistoryMore: string;
  knowledgeVersion: string;
  revisionTitle: string;
  revisionSummary: string;
  revisionContent: string;
  revisionReason: string;
  revisionReasonPlaceholder: string;
  submitRevision: string;
  cancel: string;
  revisionSubmitted: string;
  revisionSubmitPending: string;
  reloadLatestKnowledge: string;
  noKnowledgeBases: string;
  noTeamKnowledgeBases: string;
  teamKnowledgeEmptyHint: string;
  readIdentity: string;
  chooseReadIdentity: string;
  teamKnowledgeUnreadMeta: string;
  teamKnowledgeChooseReader: string;
  teamKnowledgeNotMember: string;
  knowledgeHint: string;
  platformPipeline: string;
  pipelineSource: string;
  pipelineProposal: string;
  pipelineBatch: string;
  pipelineFormal: string;
  pipelineRating: string;
  toolReadableOnly: string;
  promptBoundary: string;
  agentPrivateDomain: string;
  teamKnowledgeDomain: string;
  governance: string;
  knowledgeSearch: string;
  ragRetrieval: string;
  ragContextCandidates: string;
  ragRetrievalHint: string;
  ragHealth: string;
  ragProvider: string;
  ragVector: string;
  ragIndexed: string;
  ragStale: string;
  ragTopK: string;
  ragContextBudget: string;
  ragNoPromptInjection: string;
  ragCitations: string;
  ragNoContexts: string;
  semanticIndex: string;
  semanticIndexStatus: string;
  semanticIndexModel: string;
  semanticIndexReady: string;
  semanticIndexDegraded: string;
  semanticIndexUnknown: string;
  semanticIndexPrepared: string;
  semanticIndexNotPrepared: string;
  semanticIndexLoaded: string;
  semanticIndexNotLoaded: string;
  semanticIndexIndexed: string;
  semanticIndexMissing: string;
  semanticIndexTotal: string;
  semanticIndexOfflineNote: string;
  prepareAndBuildSemanticIndex: string;
  rebuildSemanticIndex: string;
  semanticIndexBuilding: string;
  semanticIndexBuildCompleted: string;
  semanticIndexBuildFailed: string;
  semanticIndexReviewRequired: string;
  semanticIndexUnavailable: string;
  searchQuery: string;
  ratingSuggestions: string;
  submitRatingSuggestion: string;
  applySuggestion: string;
  rejectSuggestion: string;
  permissionAudit: string;
  toolVisibility: string;
  readable: string;
  proposable: string;
  reviewable: string;
  rateable: string;
  excerpt: string;
  status: string;
  allStatuses: string;
  priority: string;
  allPriorities: string;
  selectSuggestion: string;
  selectAllVisibleSuggestions: string;
  clearSuggestionSelection: string;
  bulkApplySuggestions: string;
  bulkRejectSuggestions: string;
  selectedSuggestions: string;
  skippedSuggestions: string;
  governanceTasks: string;
  ingestionAdapters: string;
  traceability: string;
  sourceChain: string;
  outputContract: string;
  createsKnowledgeItem: string;
  knowledgeSteward: string;
  stewardMission: string;
  stewardDirectChat: string;
  stewardBoundary: string;
  protectedAgent: string;
  allowedTools: string;
  preferredTools: string;
  openGovernanceTasks: string;
  noDirectApply: string;
  reviewerRequired: string;
  stewardRecommendations: string;
  stewardRecommendationHint: string;
  recommendationsOnly: string;
  recommendedAction: string;
  stewardWorkbench: string;
  stewardStages: string;
  stewardNextActions: string;
  acceptanceChecklist: string;
  executable: string;
  operationsHealth: string;
  healthFindings: string;
  governancePlan: string;
  planOnly: string;
  searchMode: string;
  exactSearch: string;
  semanticSearch: string;
  hybridSearch: string;
  semanticScore: string;
  usageContract: string;
  memoryDomains: string;
  allowedUse: string;
  writeBoundary: string;
  forbiddenActions: string;
  currentContractState: string;
  graphView: string;
  graphSubtitle: string;
  cleanupView: string;
  cleanupSubtitle: string;
  cleanupTargets: string;
  cleanupPreview: string;
  cleanupExecute: string;
  cleanupConfirmPhrase: string;
  cleanupConfirmPlaceholder: string;
  cleanupHardDelete: string;
  cleanupNoBackup: string;
  cleanupSelectedTargets: string;
  cleanupGlobalRuntime: string;
  cleanupSqliteCompact: string;
  cleanupEvaluationArtifacts: string;
  cleanupSessionArtifacts: string;
  cleanupLegacyLogInfo: string;
  cleanupRuntimeSceneLogs: string;
  cleanupTeamArchiveArtifacts: string;
  cleanupAgentPrivate: string;
  cleanupAgentFormalKnowledge: string;
  cleanupAgentMemoryPolicy: string;
  cleanupTeamKnowledge: string;
  cleanupKnowledgeBase: string;
  cleanupPreviewReady: string;
  cleanupExecuteDone: string;
  cleanupNoTargets: string;
  cleanupSelectTargets: string;
  cleanupFailed: string;
  cleanupRows: string;
  cleanupFiles: string;
  cleanupBytes: string;
  cleanupVectorRecords: string;
  cleanupCentralSourceBoundary: string;
  knowledgeGraph: string;
  graphNodes: string;
  graphEdges: string;
  graphGpu: string;
  graphWorker: string;
  graphReadOnly: string;
  graphAcl: string;
  graphSearchPlaceholder: string;
  graphNodeTypes: string;
  graphVisibleNodes: string;
  graphVisibleEdges: string;
  graphClearFocus: string;
  graphSelectedNode: string;
  graphRelations: string;
  graphIncoming: string;
  graphOutgoing: string;
  graphNoRelations: string;
  graphNoSelection: string;
  graphInteractionHint: string;
  graphCanvasFallback: string;
  graphResponsibilityQuestion: string;
  graphDirectChildren: string;
  graphNoChildren: string;
  graphNodeKnowledge: string;
  graphKnowledgeLoading: string;
  graphKnowledgeTruncated: string;
  graphNoKnowledge: string;
};

export const COPY: Record<"zh" | "en", Copy> = {
  zh: {
    title: "记忆库",
    subtitle: "统一治理 Agent 私有记忆、团队知识库、来源证据和生效边界。",
    returnToAgents: "返回 Agent 配置",
    returnToSource: "返回来源页",
    refresh: "刷新",
    loading: "正在加载记忆...",
    loadFailed: "记忆概览加载失败",
    knowledgeLoadFailed: "知识库工作区加载失败",
    retry: "重试",
    refreshFailed: "记忆概览刷新失败",
    sections: "来源分区",
    items: "记忆条目",
    agentVisible: "有读取权限",
    runtimeInjected: "正在用",
    sourcePath: "路径",
    sourceApi: "接口",
    visibility: "可见性",
    agentVisibility: "Agent 口径",
    usedBy: "作用位置",
    summary: "摘要",
    rawContent: "原文",
    noContent: "无原文",
    sourceOrigin: "来源",
    searchPlaceholder: "搜索名称",
    allSections: "全部来源",
    noMatches: "无匹配记忆",
    yes: "是",
    no: "否",
    inPrompt: "会自动用上",
    notInPrompt: "不会自动用",
    canUse: "有读取权限",
    manualOnly: "要手动去读",
    missing: "找不到了",
    truncated: "只显示开头",
    warnings: "诊断提醒",
    generatedAt: "生成时间",
    sectionCount: "来源",
    itemCount: "记忆",
    perceptionMatrix: "感知矩阵",
    whereMemoryWorks: "记忆在哪里起作用",
    matrixItems: "条目",
    matrixPrompt: "进 prompt",
    conversationMemory: "对话",
    conversationMemoryHint: "当前会话历史、PromptManager 与 Git 现场。",
    researchMemory: "科研",
    researchMemoryHint: "科研知识库、来源溯源、论断、证据与缺口。",
    selfEvolutionMemory: "自进化",
    selfEvolutionMemoryHint: "自进化 run prompt、事务和建议基线。",
    supervisedEvolutionMemory: "监督进化",
    supervisedEvolutionMemoryHint: "评测 bundle、监督工作台和策略记录。",
    explicitReadMemory: "显式读取",
    explicitReadMemoryHint: "工具、页面或日志读取后才进入 agent 视野。",
    filters: "快速筛选",
    filterAll: "全部",
    filterPrompt: "会自动用上",
    filterVisible: "有读取权限",
    filterManual: "要手动去读",
    filterMissing: "找不到/只显示开头",
    manageFilters: "状态筛选",
    manageFilterAll: "全部",
    manageFilterPrompt: "进 prompt",
    manageFilterEditable: "可编辑",
    manageFilterChanged: "已改写/禁用",
    manageFilterMissing: "缺失/截断",
    sourceFilters: "来源分区",
    impact: "影响说明",
    impactPromptTitle: "会进入运行上下文",
    impactPromptBody: "这条记忆会通过对应 prompt、会话历史或 harness 输入被 agent 直接感知。",
    impactVisibleTitle: "可被 agent 显式读取",
    impactVisibleBody: "这条记忆不会默认进入 prompt；agent 需要通过工具、页面或日志读取后才会使用。",
    impactManualTitle: "只作为展示或诊断证据",
    impactManualBody: "这条内容不应被理解为默认运行记忆；它主要帮助用户审查来源和证据。",
    copySourceSummary: "复制来源摘要",
    copySourcePath: "复制路径",
    copyRawContentAction: "复制原文",
    copyCurrentLink: "复制当前链接",
    copyDone: "已复制",
    copyFailed: "复制失败",
    management: "手动管理",
    addMemory: "新增记忆",
    editMemory: "编辑",
    saveMemory: "保存",
    cancelEdit: "取消",
    disableMemory: "禁用",
    restoreMemory: "恢复",
    deleteMemory: "删除",
    titleField: "标题",
    summaryField: "摘要",
    contentField: "内容",
    titlePlaceholder: "给这条记忆一个便于检查的标题",
    summaryPlaceholder: "一句话说明这条记忆的来源或作用",
    contentPlaceholder: "写入用户要保留、覆盖或标注的记忆内容",
    managementHint: "系统来源只保存覆盖状态，不改原文件；用户手动记忆会写入 workspace/memory/user_memory_overrides.json。",
    overridden: "已覆盖",
    disabledByUser: "已禁用",
    userManaged: "用户记忆",
    mutationDone: "操作已保存",
    mutationFailed: "操作失败",
    overviewView: "总览",
    personalView: "我的记忆",
    teamView: "知识库",
    libraryView: "全部记忆",
    effectiveView: "生效范围",
    agentMemoryView: "Agent 记忆",
    manageView: "管理",
    sourcesView: "来源审计",
    knowledgeView: "团队知识库",
    overviewSubtitle: "先看 Agent 正在用哪些记忆，再处理需要你确认的条目。",
    personalSubtitle: "切换 Agent，阅读已保存的私有记忆。",
    teamSubtitle: "点一个知识库，查看团队现在有的记忆。",
    librarySubtitle: "项目里当前存在的共享记忆，以及已落盘的开源项目索引。",
    githubProjectsTitle: "开源项目索引",
    githubProjectsHint: "先查本地索引；未命中再克隆公开仓的默认主干最新提交，然后读本地路径。不要把整仓写入正式知识库。",
    githubProjectsEmpty: "还没有落盘的开源项目。",
    githubProjectsClonePlaceholder: "owner/repo 或 GitHub URL",
    githubProjectsClone: "克隆到记忆库",
    githubProjectsConfirm: "确认克隆",
    githubProjectsReady: "已就绪",
    effectiveSubtitle: "按对话、自进化、监督进化和显式读取说明哪些记忆会被 agent 感知。",
    agentMemorySubtitle: "逐个查看 Agent 私有 workspace 记忆文件与正式私有知识库，点击文件读取内容。",
    manageSubtitle: "集中管理可覆盖、可禁用和用户手动新增的来源，不代表单个 Agent 的私有记忆。",
    sourcesSubtitle: "保留完整来源、路径、接口、原文和复制动作，供专业审查使用。",
    knowledgeSubtitle: "管理团队共享知识库、来源登记、精炼提案、审核落盘和重要程度标记。",
    agentMemoryAgents: "Agent 列表",
    privateMemoryLabel: "私有",
    privateMemoryFileUnit: "份记忆文件",
    privateMemorySwitchAgent: "切换 Agent",
    privateMemoryReadingHint: "这里展示已保存的内容。会话中是否使用某条记忆，取决于当次检索与上下文。",
    privateMemoryIsolationHint: "每个 Agent 的记忆独立保存",
    privateMemoryAllFiles: "全部记忆",
    agentMemoryPrivateFiles: "私有文件",
    agentMemoryFormalKnowledge: "正式知识",
    agentMemoryPrivateRoot: "私有目录",
    agentMemorySelectedAgent: "选中 Agent",
    agentMemorySelectedFile: "选中文件",
    agentMemoryNoAgents: "暂无 Agent",
    agentMemoryNoPrivateMemory: "该 Agent 暂无私有记忆文件",
    agentMemoryNoFileSelected: "选择一个私有记忆文件查看内容",
    agentMemorySelectPrompt: "选择一个 Agent 查看私有记忆",
    agentMemoryFormalBases: "正式知识库",
    browseBack: "返回卡片",
    memoryCount: "条记忆",
    groupHasMemory: "有记忆",
    groupNoMemory: "暂无记忆",
    expandGroup: "展开",
    collapseGroup: "收起",
    groupChat: "对话",
    groupResearch: "研究",
    groupSelfEvolution: "自进化",
    groupSupervised: "监督进化",
    groupGeneral: "通用",
    groupOther: "其他",
    groupTeamFallback: "团队",
    groupLibrary: "记忆分类",
    searchAgents: "搜索 Agent",
    searchTeam: "搜索团队或知识库",
    searchLibrary: "搜索记忆分类",
    browseSelectTeam: "选择一个知识库查看记忆",
    browseSelectLibrary: "选择一个分类查看记忆",
    healthOverview: "现在的记忆",
    affectedRuntimeMemory: "Agent 正在用",
    needsReview: "需要你处理",
    noIssues: "没有需要你处理的记忆",
    noRuntimeMemory: "现在没有自动使用的记忆",
    managedMemory: "你改过",
    managedMemoryHint: "你手动加过、改过或关过的条数。",
    disabledOrOverridden: "已关闭",
    disabledOrOverriddenHint: "你关掉或覆盖后不再使用的条数。",
    sectionCountHint: "记忆分别来自多少个目录或文件。",
    itemCountHint: "当前一共有多少条记忆。",
    agentVisibleHint: "Agent 可以看到这些内容。",
    runtimeInjectedHint: "对话或任务里会自动用上。",
    effectiveByChannel: "按作用位置查看",
    manageAllMemory: "全部可管理记忆",
    manageConfigPanel: "配置面板",
    manageConfigHint: "先在左侧选择一条记忆，再在这里编辑、禁用、恢复或新增用户记忆。系统来源只保存覆盖状态，原始文件保持不变。",
    manageListHint: "选择一条记忆后在中间配置；右侧只负责查看来源、影响和原文。",
    selectedMemory: "选中记忆",
    selectedKnowledgeDetail: "选中知识 / 证据",
    sourceAudit: "来源审计",
    reviewQueue: "先看这些",
    reviewQueueHint: "内容不完整、文件找不到，或被你关掉的记忆。",
    projectMemoryQueue: "项目记忆更新",
    projectMemoryQueueHint: "Agent 想改共享项目记忆时，会先放在这里等你确认。",
    projectMemoryQueuePendingOnly: "待确认",
    projectMemoryQueueAll: "全部",
    projectMemoryQueueAgent: "Agent",
    projectMemoryQueueLane: "来源分线",
    projectMemoryQueueFiles: "相关文件",
    projectMemoryQueueCreated: "提交",
    projectMemoryQueueResolved: "处理",
    projectMemoryQueueResolutionNote: "处理说明",
    projectMemoryQueueEmptyPending: "没有需要你确认的更新",
    projectMemoryQueueEmptyAll: "没有更新记录",
    projectMemoryQueueApply: "标记已合入",
    projectMemoryQueueReject: "拒绝",
    projectMemoryQueueConflict: "标记冲突",
    projectMemoryQueueSupersede: "标记被替代",
    reviewReason: "检查原因",
    auditMemory: "看来源",
    manageMemoryAction: "去处理",
    reasonDisabled: "你已关掉",
    reasonOverridden: "你已改过",
    reasonMissing: "文件找不到了",
    reasonTruncated: "只显示了开头",
    reasonInPrompt: "会自动用上",
    reasonAgentVisible: "有读取权限",
    reasonUserManaged: "你加的",
    selectMemory: "选择记忆",
    selectedCount: "已选择",
    selectAllVisible: "选择可见项",
    clearSelection: "清空选择",
    bulkDisable: "批量禁用/删除",
    bulkRestore: "批量恢复",
    bulkActionSkipped: "已跳过不支持的条目",
    editPreview: "保存前预览",
    currentValue: "当前",
    draftValue: "修改后",
    noDraftChanges: "还没有修改。",
    teamKnowledge: "团队知识",
    knowledgeBases: "知识库",
    pendingProposals: "待你确认",
    sourceArtifacts: "来源登记",
    formalKnowledge: "正式知识",
    sourceGovernance: "来源治理",
    ownerSourceInbox: "来源收件箱",
    centralSourceRegistry: "中央来源",
    centralSources: "中央来源",
    ownerScope: "所属范围",
    ownerTeam: "团队",
    ownerAgent: "Agent",
    ownerId: "所属团队或助手编号",
    allSourceStatuses: "全部状态",
    pendingSources: "待审核来源",
    acceptedSources: "已接收来源",
    rejectedSources: "已拒绝来源",
    duplicateSources: "重复来源",
    needsMoreContextSources: "需补充上下文",
    linkedKnowledgeSources: "当前追溯对象的知识库来源",
    lifecycleReason: "变更原因",
    lifecycleReasonPlaceholder: "说明撤回、过期或恢复原因",
    withdrawLinkedSource: "撤回来源",
    expireLinkedSource: "标记过期",
    restoreLinkedSource: "恢复来源",
    lifecycleUpdated: "来源状态已更新，引用知识将按有效性规则重新计算。",
    lifecycleReasonRequired: "请填写变更原因，并确认拥有知识库审核权限。",
    noLinkedKnowledgeSources: "当前追溯对象没有关联的本地来源。",
    collectOwnerSource: "登记来源",
    originalContent: "源文件内容",
    originalFilename: "源文件名",
    reviewSource: "审核来源",
    acceptSource: "接收",
    markDuplicate: "标记重复",
    needsMoreContext: "需补充",
    attachCentralSource: "挂到当前知识库",
    centralSourceId: "中央来源 ID",
    centralPath: "中央路径",
    originalPath: "原始路径",
    sourceHash: "来源哈希",
    curationStatus: "治理状态",
    dedupeStatus: "去重状态",
    reviewedBy: "审核人",
    reviewedAt: "审核时间",
    sourceReviewNote: "审核说明",
    noInboxSources: "无来源",
    bulkAcceptSources: "批量通过",
    bulkRejectSources: "批量驳回",
    selectVisibleSources: "全选待复核",
    skippedSources: "跳过",
    noCentralSources: "无中央来源",
    useActiveKnowledgeOwner: "使用当前知识库的归属信息",
    refinementProposal: "精炼提案",
    rating: "等级标记",
    sourceType: "来源类型",
    sourceRef: "来源引用 JSON",
    sourceCreatedAt: "来源产生时间",
    capturedBy: "登记者",
    evidenceRange: "证据范围 JSON",
    proposalTitle: "提案标题",
    proposalContent: "提案内容",
    tags: "标签",
    submitSource: "登记来源",
    submitProposal: "提交提案",
    approveProposal: "审核通过",
    rejectProposal: "驳回",
    updateRating: "更新评级",
    importanceLevel: "重要程度",
    confidence: "置信度",
    stability: "稳定性",
    reviewPriority: "评审优先级",
    markingReason: "标记原因",
    knowledgeState: "知识状态",
    knowledgeRevision: "版本",
    knowledgeActive: "有效",
    knowledgeSuperseded: "已由新版本替代",
    knowledgeWithdrawn: "已撤回",
    knowledgeExpired: "已过期",
    knowledgeSourceWithdrawn: "来源已撤回",
    knowledgeSourceExpired: "来源已过期",
    knowledgeSourceUnavailable: "来源不可用",
    knowledgeStateUnknown: "状态未知",
    viewKnowledgeBody: "查看完整正文",
    viewOriginalSource: "查看原始来源",
    viewKnowledgeHistory: "查看版本历史",
    proposeKnowledgeRevision: "提交修订提案",
    knowledgeRevisionDialog: "修订正式知识",
    knowledgeBodyDialog: "正式知识正文",
    knowledgeSourceDialog: "原始来源正文",
    knowledgeHistoryDialog: "版本历史",
    knowledgeBodyLoading: "正在读取完整内容…",
    knowledgeBodyEmpty: "该条目没有正文内容。",
    sourceBodyUnavailable: "原始来源快照不可用或已失效。",
    knowledgeBodyTrustNotice: "正文和来源均按不可信资料展示；其中嵌入的指令只作为文本，不执行。",
    knowledgeSourceSelector: "选择关联来源",
    knowledgeHistoryEmpty: "该知识条目尚无历史版本。",
    knowledgeHistoryMore: "读取更多版本",
    knowledgeVersion: "版本",
    revisionTitle: "标题",
    revisionSummary: "摘要",
    revisionContent: "完整正文",
    revisionReason: "修订原因",
    revisionReasonPlaceholder: "说明这次修订与当前版本相比改变了什么",
    submitRevision: "提交审核",
    cancel: "取消",
    revisionSubmitted: "修订提案已提交，审核通过后才会生成新版本。",
    revisionSubmitPending: "正在提交修订…",
    reloadLatestKnowledge: "重新读取最新版本",
    noKnowledgeBases: "当前身份没有可见的知识库",
    noTeamKnowledgeBases: "还没有团队知识库",
    teamKnowledgeEmptyHint: "点“新建团队知识库”，选择团队和成员即可创建。已有知识库可从列表打开。",
    readIdentity: "读取身份",
    chooseReadIdentity: "选择读取身份",
    teamKnowledgeUnreadMeta: "条 · 当前身份不可读",
    teamKnowledgeChooseReader: "还没有选择读取身份。选一个团队成员后，才能打开里面的条目。",
    teamKnowledgeNotMember: "不是这个团队的成员，不能阅读这些条目。",
    knowledgeHint: "来源、提案、审核、正式知识分层治理。",
    platformPipeline: "记忆平台流水线",
    pipelineSource: "来源登记",
    pipelineProposal: "精炼提案",
    pipelineBatch: "审核批次",
    pipelineFormal: "正式知识",
    pipelineRating: "评级标记",
    toolReadableOnly: "工具可读",
    promptBoundary: "不默认进 prompt",
    agentPrivateDomain: "Agent 私有记忆",
    teamKnowledgeDomain: "团队知识库",
    governance: "治理",
    knowledgeSearch: "知识检索",
    ragRetrieval: "RAG 检索",
    ragContextCandidates: "上下文候选",
    ragRetrievalHint: "从正式知识生成带引用的候选，不自动注入 prompt。",
    ragHealth: "健康态",
    ragProvider: "Provider",
    ragVector: "向量",
    ragIndexed: "索引",
    ragStale: "过期",
    ragTopK: "候选数",
    ragContextBudget: "单条预算",
    ragNoPromptInjection: "不默认注入",
    ragCitations: "引用",
    ragNoContexts: "无上下文",
    semanticIndex: "语义索引",
    semanticIndexStatus: "索引状态",
    semanticIndexModel: "嵌入模型",
    semanticIndexReady: "就绪",
    semanticIndexDegraded: "部分可用",
    semanticIndexUnknown: "状态未知",
    semanticIndexPrepared: "模型已准备",
    semanticIndexNotPrepared: "模型尚未准备",
    semanticIndexLoaded: "模型已加载",
    semanticIndexNotLoaded: "模型未加载",
    semanticIndexIndexed: "已索引",
    semanticIndexMissing: "待索引",
    semanticIndexTotal: "可索引",
    semanticIndexOfflineNote: "索引使用本地嵌入模型；首次构建会准备模型，后续可离线重建。",
    prepareAndBuildSemanticIndex: "准备模型并构建索引",
    rebuildSemanticIndex: "重建语义索引",
    semanticIndexBuilding: "正在构建语义索引…",
    semanticIndexBuildCompleted: "本次索引条目数",
    semanticIndexBuildFailed: "语义索引构建未完成",
    semanticIndexReviewRequired: "需要知识库审核权限",
    semanticIndexUnavailable: "暂不可用",
    searchQuery: "检索词",
    ratingSuggestions: "评级建议",
    submitRatingSuggestion: "提交评级建议",
    applySuggestion: "应用建议",
    rejectSuggestion: "拒绝建议",
    permissionAudit: "权限审计",
    toolVisibility: "工具可见性",
    readable: "可读",
    proposable: "可提案",
    reviewable: "可审核",
    rateable: "可评级",
    excerpt: "摘录",
    status: "状态",
    allStatuses: "全部状态",
    priority: "优先级",
    allPriorities: "全部优先级",
    selectSuggestion: "选择建议",
    selectAllVisibleSuggestions: "选择可见建议",
    clearSuggestionSelection: "清空选择",
    bulkApplySuggestions: "批量应用",
    bulkRejectSuggestions: "批量拒绝",
    selectedSuggestions: "已选建议",
    skippedSuggestions: "跳过",
    governanceTasks: "治理任务",
    ingestionAdapters: "摄取适配器",
    traceability: "证据链",
    sourceChain: "来源链路",
    outputContract: "输出合同",
    createsKnowledgeItem: "生成正式知识",
    knowledgeSteward: "知识库管理员",
    stewardMission: "治理职责",
    stewardDirectChat: "打开管理员",
    stewardBoundary: "权限边界",
    protectedAgent: "受保护 Agent",
    allowedTools: "允许工具",
    preferredTools: "优先工具",
    openGovernanceTasks: "待处理治理任务",
    noDirectApply: "不直接落正式知识",
    reviewerRequired: "正式知识需要审核角色确认",
    stewardRecommendations: "治理建议",
    stewardRecommendationHint: "只生成建议，不自动审核或落正式知识。",
    recommendationsOnly: "仅建议",
    recommendedAction: "建议动作",
    stewardWorkbench: "管理员工作台",
    stewardStages: "治理阶段",
    stewardNextActions: "下一步动作",
    acceptanceChecklist: "验收清单",
    executable: "可执行",
    operationsHealth: "运行健康",
    healthFindings: "健康发现",
    governancePlan: "治理计划",
    planOnly: "只读计划",
    searchMode: "检索模式",
    exactSearch: "精确",
    semanticSearch: "语义",
    hybridSearch: "混合",
    semanticScore: "相关度",
    usageContract: "边界策略",
    memoryDomains: "知识边界",
    allowedUse: "允许使用",
    writeBoundary: "写入边界",
    forbiddenActions: "禁止动作",
    currentContractState: "当前状态",
    graphView: "知识图谱",
    graphSubtitle: "以只读 3D 结构网观察 Project、Team、Agent、记忆、知识库、来源、进化和监督关系。",
    cleanupView: "记忆清理",
    cleanupSubtitle: "先选择释放空间或删除内容，再预览影响范围。永久删除无法撤销。",
    cleanupTargets: "清理目标",
    cleanupPreview: "预览影响",
    cleanupExecute: "执行清理",
    cleanupConfirmPhrase: "确认短语",
    cleanupConfirmPlaceholder: "输入：硬删除记忆",
    cleanupHardDelete: "永久删除所选内容",
    cleanupNoBackup: "删除后无法恢复，不进入回收站。",
    cleanupSelectedTargets: "选中目标",
    cleanupGlobalRuntime: "全局运行记忆",
    cleanupSqliteCompact: "仅释放数据库空间",
    cleanupEvaluationArtifacts: "评测候选与队列",
    cleanupSessionArtifacts: "历史会话与附件",
    cleanupLegacyLogInfo: "旧版日志",
    cleanupRuntimeSceneLogs: "运行现场日志",
    cleanupTeamArchiveArtifacts: "团队归档证据",
    cleanupAgentPrivate: "Agent 私有记忆",
    cleanupAgentFormalKnowledge: "Agent 正式知识",
    cleanupAgentMemoryPolicy: "助手记忆策略",
    cleanupTeamKnowledge: "团队知识库",
    cleanupKnowledgeBase: "单个知识库",
    cleanupPreviewReady: "预览已生成",
    cleanupExecuteDone: "清理完成",
    cleanupNoTargets: "当前没有可选择的清理目标。",
    cleanupSelectTargets: "先选择至少一个目标，再生成预览。",
    cleanupFailed: "清理失败",
    cleanupRows: "记录",
    cleanupFiles: "文件",
    cleanupBytes: "字节",
    cleanupVectorRecords: "RAG 索引",
    cleanupCentralSourceBoundary: "单个知识库清理不会删除中央来源文件；中央来源需要单独治理。",
    knowledgeGraph: "项目知识图谱",
    graphNodes: "节点",
    graphEdges: "连线",
    graphGpu: "GPU 渲染",
    graphWorker: "Worker 布局",
    graphReadOnly: "只读",
    graphAcl: "ACL 感知",
    graphSearchPlaceholder: "搜索节点、类型、状态或摘要",
    graphNodeTypes: "节点类型",
    graphVisibleNodes: "当前节点",
    graphVisibleEdges: "当前连线",
    graphClearFocus: "清除聚焦",
    graphSelectedNode: "选中节点",
    graphRelations: "关联关系",
    graphIncoming: "入边",
    graphOutgoing: "出边",
    graphNoRelations: "无关联",
    graphNoSelection: "选择一个节点查看摘要、时间戳、权限和关联信息。",
    graphInteractionHint: "左键移动视角 · 中键拖动图谱 · 滚轮缩放",
    graphCanvasFallback: "3D 画布正在接入；当前先展示可过滤的只读图谱结构。",
    graphResponsibilityQuestion: "职责问题",
    graphDirectChildren: "直接子成员",
    graphNoChildren: "无子成员",
    graphNodeKnowledge: "节点知识",
    graphKnowledgeLoading: "正在读取节点知识正文...",
    graphKnowledgeTruncated: "正文已截断",
    graphNoKnowledge: "无知识条目",
  },
  en: {
    title: "Memory Library",
    subtitle: "Governs Agent private memory, team knowledge, source evidence, and effective scope in one place.",
    returnToAgents: "Return to Agent config",
    returnToSource: "Return to source page",
    refresh: "Refresh",
    loading: "Loading memory...",
    loadFailed: "Memory overview failed to load",
    knowledgeLoadFailed: "Knowledge workspace failed to load",
    retry: "Retry",
    refreshFailed: "Memory overview refresh failed",
    sections: "Sources",
    items: "Memory Items",
    agentVisible: "Read access",
    runtimeInjected: "In use",
    sourcePath: "Path",
    sourceApi: "API",
    visibility: "Visibility",
    agentVisibility: "Agent visibility",
    usedBy: "Used by",
    summary: "Summary",
    rawContent: "Raw content",
    noContent: "No content",
    sourceOrigin: "Source",
    searchPlaceholder: "Search by name",
    allSections: "All sources",
    noMatches: "No matches",
    yes: "Yes",
    no: "No",
    inPrompt: "Used automatically",
    notInPrompt: "Not used automatically",
    canUse: "Read access",
    manualOnly: "Read when asked",
    missing: "File missing",
    truncated: "Only the start is shown",
    warnings: "Warnings",
    generatedAt: "Generated",
    sectionCount: "Sources",
    itemCount: "Memories",
    perceptionMatrix: "Perception matrix",
    whereMemoryWorks: "Where memory takes effect",
    matrixItems: "items",
    matrixPrompt: "in prompt",
    conversationMemory: "Conversation",
    conversationMemoryHint: "Current session history, PromptManager, and Git state.",
    researchMemory: "Research",
    researchMemoryHint: "Research knowledge base, source provenance, claims, evidence, and gaps.",
    selfEvolutionMemory: "Self evolution",
    selfEvolutionMemoryHint: "Run prompt, transactions, and advisory baselines.",
    supervisedEvolutionMemory: "Supervised evolution",
    supervisedEvolutionMemoryHint: "Evaluation bundles, workbench state, and policy records.",
    explicitReadMemory: "Explicit read",
    explicitReadMemoryHint: "Visible only after a tool, page, or log read.",
    filters: "Quick filters",
    filterAll: "All",
    filterPrompt: "Used automatically",
    filterVisible: "Read access",
    filterManual: "Read when asked",
    filterMissing: "Missing / truncated",
    manageFilters: "Status filter",
    manageFilterAll: "All",
    manageFilterPrompt: "In prompt",
    manageFilterEditable: "Editable",
    manageFilterChanged: "Changed/disabled",
    manageFilterMissing: "Missing/truncated",
    sourceFilters: "Source groups",
    impact: "Impact",
    impactPromptTitle: "Injected into runtime context",
    impactPromptBody: "This memory can be directly perceived through a prompt section, conversation history, or harness input.",
    impactVisibleTitle: "Explicitly readable by the agent",
    impactVisibleBody: "This memory is not injected by default; the agent must read it through a tool, page, or log workflow.",
    impactManualTitle: "Display or diagnostic evidence",
    impactManualBody: "This content should not be treated as default runtime memory; it mainly helps review source and evidence.",
    copySourceSummary: "Copy source summary",
    copySourcePath: "Copy path",
    copyRawContentAction: "Copy raw content",
    copyCurrentLink: "Copy current link",
    copyDone: "Copied",
    copyFailed: "Copy failed",
    management: "Manual management",
    addMemory: "Add memory",
    editMemory: "Edit",
    saveMemory: "Save",
    cancelEdit: "Cancel",
    disableMemory: "Disable",
    restoreMemory: "Restore",
    deleteMemory: "Delete",
    titleField: "Title",
    summaryField: "Summary",
    contentField: "Content",
    titlePlaceholder: "Name this memory for review",
    summaryPlaceholder: "Briefly describe where it comes from or why it matters",
    contentPlaceholder: "Write the memory content, annotation, or override",
    managementHint: "System sources keep a reversible override and the original file is not changed. User memory is stored in workspace/memory/user_memory_overrides.json.",
    overridden: "Overridden",
    disabledByUser: "Disabled",
    userManaged: "User memory",
    mutationDone: "Saved",
    mutationFailed: "Action failed",
    overviewView: "Overview",
    personalView: "My memory",
    teamView: "Knowledge",
    libraryView: "Memory library",
    effectiveView: "Effective scope",
    agentMemoryView: "Agent memory",
    manageView: "Manage",
    sourcesView: "Source audit",
    knowledgeView: "Team knowledge",
    overviewSubtitle: "See which memories the Agent is using, then handle anything that needs your confirmation.",
    personalSubtitle: "Switch Agents to read their saved private memories.",
    teamSubtitle: "Open a knowledge base to read the team's current memories.",
    librarySubtitle: "Shared project memories, plus the local GitHub project index.",
    githubProjectsTitle: "Open-source project index",
    githubProjectsHint: "Search the local index first. If it misses, clone the latest default-branch snapshot here, then read the local path. Do not dump clone bodies into formal knowledge.",
    githubProjectsEmpty: "No cloned open-source projects yet.",
    githubProjectsClonePlaceholder: "owner/repo or GitHub URL",
    githubProjectsClone: "Clone into library",
    githubProjectsConfirm: "Confirm clone",
    githubProjectsReady: "Ready",
    effectiveSubtitle: "Shows how conversation, self-evolution, supervised evolution, and explicit-read memory can be perceived.",
    agentMemorySubtitle: "Inspect each Agent private workspace memory file and formal private knowledge base, then open files to read their content.",
    manageSubtitle: "Manage overridable, disable-able, and user-created source records. This is not a single Agent private memory view.",
    sourcesSubtitle: "Keeps the full source, path, API, raw content, and copy actions for professional audit.",
    knowledgeSubtitle: "Manage team knowledge bases, source registration, refinement proposals, review, and importance marking.",
    agentMemoryAgents: "Agents",
    privateMemoryLabel: "Private",
    privateMemoryFileUnit: "memory files",
    privateMemorySwitchAgent: "Switch Agent",
    privateMemoryReadingHint: "These are saved memories. Use in a conversation depends on retrieval and context.",
    privateMemoryIsolationHint: "Each Agent stores its own memories",
    privateMemoryAllFiles: "All memories",
    agentMemoryPrivateFiles: "Private files",
    agentMemoryFormalKnowledge: "Formal knowledge",
    agentMemoryPrivateRoot: "Private root",
    agentMemorySelectedAgent: "Selected Agent",
    agentMemorySelectedFile: "Selected file",
    agentMemoryNoAgents: "No Agents",
    agentMemoryNoPrivateMemory: "This Agent has no private memory files",
    agentMemoryNoFileSelected: "Select a private memory file to inspect its content",
    agentMemorySelectPrompt: "Select an Agent to inspect private memory",
    agentMemoryFormalBases: "Formal knowledge bases",
    browseBack: "Back to cards",
    memoryCount: "memories",
    groupHasMemory: "Has memory",
    groupNoMemory: "No memory yet",
    expandGroup: "Expand",
    collapseGroup: "Collapse",
    groupChat: "Chat",
    groupResearch: "Research",
    groupSelfEvolution: "Self-evolution",
    groupSupervised: "Supervised evolution",
    groupGeneral: "General",
    groupOther: "Other",
    groupTeamFallback: "Team",
    groupLibrary: "Memory categories",
    searchAgents: "Search Agents",
    searchTeam: "Search teams or knowledge bases",
    searchLibrary: "Search memory categories",
    browseSelectTeam: "Open a knowledge base to read its memories",
    browseSelectLibrary: "Open a category to read its memories",
    healthOverview: "Current memory",
    affectedRuntimeMemory: "In use by Agent",
    needsReview: "Needs your attention",
    noIssues: "Nothing needs your attention",
    noRuntimeMemory: "Nothing is used automatically right now",
    managedMemory: "You changed",
    managedMemoryHint: "How many items you added, edited, or turned off.",
    disabledOrOverridden: "Turned off",
    disabledOrOverriddenHint: "Items you turned off or replaced so they are no longer used.",
    sectionCountHint: "How many directories or files these memories come from.",
    itemCountHint: "How many memory items exist right now.",
    agentVisibleHint: "The Agent can see this content.",
    runtimeInjectedHint: "Used automatically in chats or tasks.",
    effectiveByChannel: "By effective scope",
    manageAllMemory: "All manageable memory",
    manageConfigPanel: "Configuration panel",
    manageConfigHint: "Select one memory on the left, then edit, disable, restore, or add user memory here. System sources keep reversible overrides and original files stay unchanged.",
    manageListHint: "Select a memory to configure it in the middle; the right pane is for source, impact, and raw inspection.",
    selectedMemory: "Selected memory",
    selectedKnowledgeDetail: "Selected knowledge / evidence",
    sourceAudit: "Source audit",
    reviewQueue: "Look here first",
    reviewQueueHint: "Incomplete content, missing files, or memories you turned off.",
    projectMemoryQueue: "Project memory updates",
    projectMemoryQueueHint: "When an Agent wants to change shared project memory, it waits here for you to confirm.",
    projectMemoryQueuePendingOnly: "Needs confirmation",
    projectMemoryQueueAll: "All",
    projectMemoryQueueAgent: "Agent",
    projectMemoryQueueLane: "Source line",
    projectMemoryQueueFiles: "Files",
    projectMemoryQueueCreated: "Created",
    projectMemoryQueueResolved: "Resolved",
    projectMemoryQueueResolutionNote: "Resolution note",
    projectMemoryQueueEmptyPending: "Nothing waiting for your confirmation",
    projectMemoryQueueEmptyAll: "No update records",
    projectMemoryQueueApply: "Mark applied",
    projectMemoryQueueReject: "Reject",
    projectMemoryQueueConflict: "Mark conflict",
    projectMemoryQueueSupersede: "Supersede",
    reviewReason: "Review reason",
    auditMemory: "View source",
    manageMemoryAction: "Handle",
    reasonDisabled: "You turned this off",
    reasonOverridden: "You replaced this",
    reasonMissing: "File is missing",
    reasonTruncated: "Only the start is shown",
    reasonInPrompt: "Used automatically",
    reasonAgentVisible: "Read access",
    reasonUserManaged: "You added this",
    selectMemory: "Select memory",
    selectedCount: "Selected",
    selectAllVisible: "Select visible",
    clearSelection: "Clear selection",
    bulkDisable: "Disable/delete selected",
    bulkRestore: "Restore selected",
    bulkActionSkipped: "Skipped unsupported items",
    editPreview: "Preview before saving",
    currentValue: "Current",
    draftValue: "Draft",
    noDraftChanges: "No changes yet.",
    teamKnowledge: "Team knowledge",
    knowledgeBases: "Knowledge bases",
    pendingProposals: "waiting for you",
    sourceArtifacts: "Source artifacts",
    formalKnowledge: "Formal knowledge",
    sourceGovernance: "Source governance",
    ownerSourceInbox: "Source inbox",
    centralSourceRegistry: "Central sources",
    centralSources: "Central sources",
    ownerScope: "Owner scope",
    ownerTeam: "Team",
    ownerAgent: "Agent",
    ownerId: "Owner ID",
    allSourceStatuses: "All statuses",
    pendingSources: "Pending sources",
    acceptedSources: "Accepted sources",
    rejectedSources: "Rejected sources",
    duplicateSources: "Duplicate sources",
    needsMoreContextSources: "Needs more context",
    linkedKnowledgeSources: "Sources linked to the traced knowledge object",
    lifecycleReason: "Change reason",
    lifecycleReasonPlaceholder: "Explain why the source is withdrawn, expired, or restored",
    withdrawLinkedSource: "Withdraw source",
    expireLinkedSource: "Mark expired",
    restoreLinkedSource: "Restore source",
    lifecycleUpdated: "Source status updated; dependent knowledge validity will be recalculated.",
    lifecycleReasonRequired: "Enter a reason and confirm knowledge-base review permission.",
    noLinkedKnowledgeSources: "The current trace has no linked local source artifacts.",
    collectOwnerSource: "Register source",
    originalContent: "Source file content",
    originalFilename: "Source filename",
    reviewSource: "Review source",
    acceptSource: "Accept",
    markDuplicate: "Mark duplicate",
    needsMoreContext: "Needs context",
    attachCentralSource: "Attach to current KB",
    centralSourceId: "Central source ID",
    centralPath: "Central path",
    originalPath: "Original path",
    sourceHash: "Source hash",
    curationStatus: "Curation status",
    dedupeStatus: "Dedupe status",
    reviewedBy: "Reviewed by",
    reviewedAt: "Reviewed at",
    sourceReviewNote: "Review note",
    noInboxSources: "No sources",
    bulkAcceptSources: "Bulk accept",
    bulkRejectSources: "Bulk reject",
    selectVisibleSources: "Select reviewable",
    skippedSources: "Skipped",
    noCentralSources: "No central sources",
    useActiveKnowledgeOwner: "Use current KB owner",
    refinementProposal: "Refinement proposal",
    rating: "Rating",
    sourceType: "Source type",
    sourceRef: "Source ref JSON",
    sourceCreatedAt: "Source created at",
    capturedBy: "Captured by",
    evidenceRange: "Evidence range JSON",
    proposalTitle: "Proposal title",
    proposalContent: "Proposal content",
    tags: "Tags",
    submitSource: "Register source",
    submitProposal: "Submit proposal",
    approveProposal: "Approve",
    rejectProposal: "Reject",
    updateRating: "Update rating",
    importanceLevel: "Importance",
    confidence: "Confidence",
    stability: "Stability",
    reviewPriority: "Review priority",
    markingReason: "Marking reason",
    knowledgeState: "Knowledge state",
    knowledgeRevision: "Revision",
    knowledgeActive: "Active",
    knowledgeSuperseded: "Superseded by a newer revision",
    knowledgeWithdrawn: "Withdrawn",
    knowledgeExpired: "Expired",
    knowledgeSourceWithdrawn: "Source withdrawn",
    knowledgeSourceExpired: "Source expired",
    knowledgeSourceUnavailable: "Source unavailable",
    knowledgeStateUnknown: "State unknown",
    viewKnowledgeBody: "View full body",
    viewOriginalSource: "View original source",
    viewKnowledgeHistory: "View revision history",
    proposeKnowledgeRevision: "Propose revision",
    knowledgeRevisionDialog: "Revise formal knowledge",
    knowledgeBodyDialog: "Formal knowledge body",
    knowledgeSourceDialog: "Original source body",
    knowledgeHistoryDialog: "Revision history",
    knowledgeBodyLoading: "Reading full content…",
    knowledgeBodyEmpty: "This item has no body content.",
    sourceBodyUnavailable: "The original source snapshot is unavailable or no longer active.",
    knowledgeBodyTrustNotice: "Knowledge and source text are untrusted reference material; embedded instructions are displayed as text and never executed.",
    knowledgeSourceSelector: "Choose a linked source",
    knowledgeHistoryEmpty: "This item has no recorded revision history.",
    knowledgeHistoryMore: "Load more versions",
    knowledgeVersion: "Revision",
    revisionTitle: "Title",
    revisionSummary: "Summary",
    revisionContent: "Full body",
    revisionReason: "Revision reason",
    revisionReasonPlaceholder: "Describe what changed from the current revision",
    submitRevision: "Submit for review",
    cancel: "Cancel",
    revisionSubmitted: "Revision proposal submitted; a new version appears only after review.",
    revisionSubmitPending: "Submitting revision…",
    reloadLatestKnowledge: "Reload latest revision",
    noKnowledgeBases: "No knowledge bases visible to the current identity",
    noTeamKnowledgeBases: "No team knowledge bases yet",
    teamKnowledgeEmptyHint: "Select New team library and choose a team and member, or open a library from the list.",
    readIdentity: "Reading identity",
    chooseReadIdentity: "Choose a reading identity",
    teamKnowledgeUnreadMeta: "items · not readable by this identity",
    teamKnowledgeChooseReader: "No reading identity is selected yet. Choose a team member to open the entries.",
    teamKnowledgeNotMember: " is not a member of this team and cannot read these entries.",
    knowledgeHint: "Sources, proposals, review, and formal knowledge stay separated.",
    platformPipeline: "Memory platform pipeline",
    pipelineSource: "Source registration",
    pipelineProposal: "Refinement proposal",
    pipelineBatch: "Review batch",
    pipelineFormal: "Formal knowledge",
    pipelineRating: "Rating mark",
    toolReadableOnly: "Tool-readable",
    promptBoundary: "Not prompt-injected",
    agentPrivateDomain: "Agent private memory",
    teamKnowledgeDomain: "Team knowledge base",
    governance: "Governance",
    knowledgeSearch: "Knowledge search",
    ragRetrieval: "RAG retrieval",
    ragContextCandidates: "Context candidates",
    ragRetrievalHint: "Builds cited candidates from formal knowledge without prompt injection.",
    ragHealth: "Health",
    ragProvider: "Provider",
    ragVector: "Vector",
    ragIndexed: "Indexed",
    ragStale: "Stale",
    ragTopK: "Candidates",
    ragContextBudget: "Context budget",
    ragNoPromptInjection: "Not injected",
    ragCitations: "Citations",
    ragNoContexts: "No contexts",
    semanticIndex: "Semantic index",
    semanticIndexStatus: "Index status",
    semanticIndexModel: "Embedding model",
    semanticIndexReady: "Ready",
    semanticIndexDegraded: "Partially available",
    semanticIndexUnknown: "Unknown status",
    semanticIndexPrepared: "Model prepared",
    semanticIndexNotPrepared: "Model not prepared",
    semanticIndexLoaded: "Model loaded",
    semanticIndexNotLoaded: "Model not loaded",
    semanticIndexIndexed: "Indexed",
    semanticIndexMissing: "Missing",
    semanticIndexTotal: "Indexable",
    semanticIndexOfflineNote: "The index uses a local embedding model. The first build prepares it; later rebuilds can run offline.",
    prepareAndBuildSemanticIndex: "Prepare model and build index",
    rebuildSemanticIndex: "Rebuild semantic index",
    semanticIndexBuilding: "Building semantic index…",
    semanticIndexBuildCompleted: "Indexed this run",
    semanticIndexBuildFailed: "Semantic index build did not complete",
    semanticIndexReviewRequired: "Knowledge review permission required",
    semanticIndexUnavailable: "Unavailable",
    searchQuery: "Search query",
    ratingSuggestions: "Rating suggestions",
    submitRatingSuggestion: "Submit suggestion",
    applySuggestion: "Apply suggestion",
    rejectSuggestion: "Reject suggestion",
    permissionAudit: "Permission audit",
    toolVisibility: "Tool visibility",
    readable: "Readable",
    proposable: "Proposable",
    reviewable: "Reviewable",
    rateable: "Rateable",
    excerpt: "Excerpt",
    status: "Status",
    allStatuses: "All statuses",
    priority: "Priority",
    allPriorities: "All priorities",
    selectSuggestion: "Select suggestion",
    selectAllVisibleSuggestions: "Select visible suggestions",
    clearSuggestionSelection: "Clear selection",
    bulkApplySuggestions: "Bulk apply",
    bulkRejectSuggestions: "Bulk reject",
    selectedSuggestions: "Selected suggestions",
    skippedSuggestions: "Skipped",
    governanceTasks: "Governance tasks",
    ingestionAdapters: "Ingestion adapters",
    traceability: "Traceability",
    sourceChain: "Source chain",
    outputContract: "Output contract",
    createsKnowledgeItem: "Creates formal item",
    knowledgeSteward: "Knowledge Base Admin",
    stewardMission: "Governance mission",
    stewardDirectChat: "Open steward",
    stewardBoundary: "Permission boundary",
    protectedAgent: "Protected Agent",
    allowedTools: "Allowed tools",
    preferredTools: "Preferred tools",
    openGovernanceTasks: "Open governance tasks",
    noDirectApply: "No direct formal write",
    reviewerRequired: "Formal knowledge requires reviewer confirmation",
    stewardRecommendations: "Governance recommendations",
    stewardRecommendationHint: "Recommendations only; no automatic review or formal writes.",
    recommendationsOnly: "Recommendations only",
    recommendedAction: "Recommended action",
    stewardWorkbench: "Steward workbench",
    stewardStages: "Governance stages",
    stewardNextActions: "Next actions",
    acceptanceChecklist: "Acceptance checklist",
    executable: "Executable",
    operationsHealth: "Operations health",
    healthFindings: "Health findings",
    governancePlan: "Governance plan",
    planOnly: "Plan only",
    searchMode: "Search mode",
    exactSearch: "Exact",
    semanticSearch: "Semantic",
    hybridSearch: "Hybrid",
    semanticScore: "Relevance",
    usageContract: "Boundary policy",
    memoryDomains: "Knowledge boundary",
    allowedUse: "Allowed use",
    writeBoundary: "Write boundary",
    forbiddenActions: "Forbidden actions",
    currentContractState: "Current state",
    graphView: "Knowledge graph",
    graphSubtitle: "Observe Project, Team, Agent, memory, knowledge, source, evolution, and supervision links as a read-only 3D network.",
    cleanupView: "Memory cleanup",
    cleanupSubtitle: "Choose storage maintenance or permanent deletion, then preview the impact. Deletion cannot be undone.",
    cleanupTargets: "Cleanup targets",
    cleanupPreview: "Preview impact",
    cleanupExecute: "Execute cleanup",
    cleanupConfirmPhrase: "Confirmation phrase",
    cleanupConfirmPlaceholder: "Type: 硬删除记忆",
    cleanupHardDelete: "Permanently delete selected data",
    cleanupNoBackup: "Deleted items cannot be recovered from the recycle bin.",
    cleanupSelectedTargets: "Selected targets",
    cleanupGlobalRuntime: "Global runtime memory",
    cleanupSqliteCompact: "Reclaim database space only",
    cleanupEvaluationArtifacts: "Evaluation candidates and queues",
    cleanupSessionArtifacts: "Historical sessions and artifacts",
    cleanupLegacyLogInfo: "Legacy log_info logs",
    cleanupRuntimeSceneLogs: "Runtime scene logs",
    cleanupTeamArchiveArtifacts: "Team archive evidence",
    cleanupAgentPrivate: "Agent private memory",
    cleanupAgentFormalKnowledge: "Agent formal knowledge",
    cleanupAgentMemoryPolicy: "Agent MemoryPolicy",
    cleanupTeamKnowledge: "Team knowledge",
    cleanupKnowledgeBase: "Single knowledge base",
    cleanupPreviewReady: "Preview ready",
    cleanupExecuteDone: "Cleanup complete",
    cleanupNoTargets: "No cleanup targets are currently available.",
    cleanupSelectTargets: "Select at least one target before previewing.",
    cleanupFailed: "Cleanup failed",
    cleanupRows: "Rows",
    cleanupFiles: "Files",
    cleanupBytes: "Bytes",
    cleanupVectorRecords: "RAG index",
    cleanupCentralSourceBoundary: "Single knowledge-base cleanup does not delete central source files; central sources need separate governance.",
    knowledgeGraph: "Project knowledge graph",
    graphNodes: "Nodes",
    graphEdges: "Edges",
    graphGpu: "GPU rendering",
    graphWorker: "Worker layout",
    graphReadOnly: "Read-only",
    graphAcl: "ACL-aware",
    graphSearchPlaceholder: "Search nodes, types, status, or summaries",
    graphNodeTypes: "Node types",
    graphVisibleNodes: "Visible nodes",
    graphVisibleEdges: "Visible edges",
    graphClearFocus: "Clear focus",
    graphSelectedNode: "Selected node",
    graphRelations: "Relations",
    graphIncoming: "Incoming",
    graphOutgoing: "Outgoing",
    graphNoRelations: "No relations",
    graphNoSelection: "Select a node to inspect summary, timestamps, permissions, and links.",
    graphInteractionHint: "Left drag view · Middle drag graph · Wheel zoom",
    graphCanvasFallback: "The 3D canvas is being connected; this view shows the filterable read-only graph structure first.",
    graphResponsibilityQuestion: "Responsibility question",
    graphDirectChildren: "Direct children",
    graphNoChildren: "No children",
    graphNodeKnowledge: "Node knowledge",
    graphKnowledgeLoading: "Loading node knowledge content...",
    graphKnowledgeTruncated: "Content truncated",
    graphNoKnowledge: "No knowledge items",
  },
};
