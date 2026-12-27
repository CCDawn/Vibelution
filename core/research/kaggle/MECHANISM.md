# P11 员工流失赛的机制特征与分组融合

Linux 离线入口只读官方训练表、比赛快照和 [P10](DEEP.md) 的封存结果。它不读取测试集，不连接 Kaggle，不产生提交文件。使用现有 NumPy、g++ 和 OpenMP。P10 指向 study/final/report.json，PIN 来自独立核对的 P10 报告文件摘要。OUT 为新目录。

```bash
umask 077
export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1 OMP_WAIT_POLICY=PASSIVE
args=(https://www.kaggle.com/competitions/playground-series-s6e12
      --train "$TRAIN" --snapshot "$SNAPSHOT" --prior "$P10" --prior-sha256 "$PIN"
      --output "$OUT/study" --workers 9)
python -m core.research.kaggle.mechanism "${args[@]}"
python -m core.research.kaggle.mechanism "${args[@]}" --audit
```

开发阶段支持 1 到 9 个并行作业，内存紧张时降低 workers。重放时要求原协议、数据和实现摘要一致，重训并逐行核对两批预测及特征发现记录。未结算的作业须先核查。完整报告由 study/report.json 的 data 字段提供。

## 只开启一次的留出集

按完整特征向量分组，先复原 P9、P10 的三个旧留出集。用固定种子 61228 打乱其并集以外的组，取总组数的五分之一作新留出集，剩余样本重分三个开发折。新分组不按标签平衡，复原旧划分时沿用旧的标签分层。同一留出集切成三个不交叠的块，仅检查方向，主指标在完整留出集上计算。曾用于开发的样本仍可能带有历史选型偏差。

P10 三组均选过的 11 路加 MLP 在新划分上重训，所有层重新拟合，不沿用旧预测。开发折外预测用于学习权重。每次再留出一个开发折评估融合，基模型训练集互有重叠，这些分数仅作选择。相对新 P10 对照，开发 AUC 提升须严格超过 0.00001 且至少两折胜出。自适应方案相对固定融合也须满足同一条件。封存完整规则、开发预测摘要后才训练最终模型并评分。对照的历史均值不能直接用于计算增益。

## 消融与解释

| 报告字段 | 观察内容 |
| --- | --- |
| shrink | 逐值效应按精确值、整数位、小数位、收入档使用不同正则强度 |
| raw_tree | 在上述初始分上按原始字段训练浅树 |
| structure | 加入按训练折平滑共现提升度排序的字段对、履历差值、收入和评分衍生量 |
| pairs、triples | 用两半训练组的残差方向筛选二阶组合，再扩展到三阶。固定树深、轮数和采样预算分别复核 |
| static | 在 P10 的 12 路上增加上述 5 路，学习一组全局非负权重 |
| adaptive | 根据工龄顺序冲突或推算开始工作年龄低于 16 岁、五路模型对数几率分歧是否超过开发上四分位数，形成四组。局部权重向全局收缩，组样本不足 1000 或只有单类时回退到全局 |

artifact.diagnostics 提供最终拟合样本的整数聚集率、履历冲突率、字段依赖及入选组合。正的共现提升度表示高于独立重组下的预期。该分析只能提出生成机制假设。相关性、异常标记和模型误差均不能解释为员工离职的因果效应。

confirmation.attribution 将每个错序正负样本对的损失均分给两端，并列计半。四组 p10ErrorMass 相加为 1 减 P10 AUC，gain 相加为入选模型的 AUC 增量。配对区间仅针对当前拟合函数和留出样本，消融指标只作诊断。公开榜对应不同样本，禁止用本地分数推算真实名次。

## 补充实验

在主实验复核后另行冻结补充设计，用种子 61229 排除旧划分与本轮主实验的全部留出组，按相同规模重新分组。17 路候选与融合权重全部重训。使用主实验的模型种子控制初始化差异。FIRST_PIN 是独立核对过的主报告文件摘要。

```bash
extra=(--train "$TRAIN" --snapshot "$SNAPSHOT" --prior "$P10" --prior-sha256 "$PIN"
       --first "$OUT/study/report.json" --first-sha256 "$FIRST_PIN"
       --output "$OUT/risk" --workers 9)
python -m core.research.kaggle.mechanism_risk "${extra[@]}"
python -m core.research.kaggle.mechanism_risk "${extra[@]}" --audit
```

risk 以固定融合为中心，计算各路对数几率相对中心的差值，用中心概率的一次和二次项调节这些差值，通过带 L2 正则的逻辑回归拟合。该修正允许负系数。它要在开发折分别超过 P10、固定融合和分组融合才会入选，否则 selected 保留 P10。p11 表示在本次数据重新应用主实验的选择流程。risk-p10 用于研究该机制，即使未晋级也要报告。

两轮均要求留出集相对 P10 的配对 95% 区间下界高于零且三个块中至少两块胜出，才能报告有复核支持的提升。补充实验属于看过主结果后的探索。两次留出样本不交叠，但训练样本有交叠，不合并区间或挑选更高的一轮作为总成绩。
