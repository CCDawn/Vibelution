# P10 员工流失预测的神经网络、生成式模型和融合

本阶段沿用 [P9](FRONTIER.md) 的三组开发折与留出集。P9 为同时含 study 和 refinement 的父目录，PIN 是已验收的 refinement/report.json 的文件摘要。保留两轮原始报告、预测和封存记录。TRAIN 和 SNAPSHOT 是生成这些记录的官方训练集和快照。OUT 选用独立目录。

## Linux 离线运行

```bash
umask 077
export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1
args=(https://www.kaggle.com/competitions/playground-series-s6e12
      --train "$TRAIN" --snapshot "$SNAPSHOT" --prior "$P9" --prior-sha256 "$PIN"
      --output "$OUT/study" --workers 3)
python -m core.research.kaggle.deep "${args[@]}"
python -m core.research.kaggle.deep "${args[@]}" --audit
```

默认 1 个并行分组，最高 3 个，每组最多并行 3 个训练折。内存不足时调低 workers。使用已有 NumPy，固定 BLAS 线程数。运行会比对原数据摘要和版本、校验组别、还原 P9 补充实验的折内行顺序并核对起点分数。协议变化须另开输出目录。重复打开完整结果会重放，预留未结算的任务先核查。复核模式使用已有 P9 预测，重训 P10 所有模型，比较逐行预测和独立计分。无需联网、比赛测试集或提交权限。

## 学习路径

| 名称 | 方法 |
| --- | --- |
| independent | 对离职与留任两类分别估计每个字段的概率质量函数，加平滑后累加对数似然比 |
| conditional | 用有向无环的字段依赖关系替换部分边际分布，例如按职级估计收入。样本稀少时回退到该类别的边际分布 |
| field | 通过内层分组交叉拟合取得字段似然比和条件修正项，训练正则化逻辑回归 |
| mlp | 数值、独热和交叉拟合的逐值、数位、交互编码，64 和 32 个隐藏单元，ReLU |
| residual | 对 field 的对数几率预测做修正，输入似然比及编码，两层分别为 48 和 24 个单元，tanh |

离散编码和归一化以外层训练行拟合。两条网络均用小批量 AdamW、两个初始化种子，每个种子训练八轮，平均最后三轮的输出。生成式模型估计条件分布并通过贝叶斯法则预测，不产生合成标签。表格深度模型的相关背景可参阅 [Revisiting Deep Learning Models for Tabular Data](https://arxiv.org/abs/2106.11959)。

## 如何判断互补性

把历史 11 路折外预测和新增 5 路预测对齐。每次留出一个开发折，在另两个开发折的基模型预测上拟合融合权重，按留出折收集结果。refit 仅用 P9 的 11 列，plus_mlp 添加独立网络，plus_density 添加三列生成式相关预测，all 使用全部 16 列。残差网络用到了生成式预测，只有完整组合包含它。比较时每个方案重新拟合非负且总和为一的权重。

相对 refit，开发折合并 AUC 提升严格超过 0.00001 且至少两折胜出才允许晋级。按开发分从合格方案中选择，全部不合格则保留 P9。固定权重和选择后再评估留出集。基模型的训练折存在重叠，所以融合层的分折结果只用于选型。成对区间按划分分别计算，不合并推断。

## 补充实验

PIN10 是已核对的 study/final/report.json 摘要。补充实验在主实验评分后设计，属于探索。对数值字段的离散秩做正态变换，用各类别内的相关矩阵构造高斯 Copula 密度修正项，向单位矩阵收缩 5%。并列值取分布区间中点，离散数据的似然为近似。对比 independent，另用开发折学习与主方案的融合比例，仍按相同门槛晋级。

```bash
extra=(--train "$TRAIN" --snapshot "$SNAPSHOT" --prior "$P9"
       --root "$OUT" --pin "$PIN10" --output "$OUT/density")
python -m core.research.kaggle.deep_density "${extra[@]}"
python -m core.research.kaggle.deep_density "${extra[@]}" --audit
```

报告中的分数来自官方训练表内重复划分。公开榜阈值仅供参考，实际排名未测。
