# P9 员工流失预测的离线训练和融合

沿用 P8 的官方训练集、分组和封存流程。入口为离线研究命令，工作台和提交链路保持原样。在 Linux 开发环境运行，需已有 NumPy、支持 C++17 和 OpenMP 的 g++。只编译仓内的直方图实现，临时库加载后随即删除。每次运行只使用本地训练集，不生成提交文件。

## 运行和重放

令 TRAIN、SNAPSHOT 指向同一场比赛的官方训练表和快照，P8 指向 P8 的 study 目录。PIN 为已验收的 P8 最终报告文件摘要。OUT 选用新的本地成果目录。先单独检索，再锁定清单离线训练。没有联网需求时可直接用先前通过核验的清单。命令中的 local 可换成已配置的 laptop 只读入口。

```bash
umask 077
mkdir -p "$OUT"
export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1 OMP_WAIT_POLICY=PASSIVE
python -m core.research.kaggle.frontier_search --profile local --output "$OUT/catalog.json"
study=(https://www.kaggle.com/competitions/playground-series-s6e12
       --train "$TRAIN" --snapshot "$SNAPSHOT" --catalog "$OUT/catalog.json"
       --prior "$P8/final/report.json" --prior-sha256 "$PIN" --output "$OUT/study" --workers 3)
python -m core.research.kaggle.frontier "${study[@]}"
python -m core.research.kaggle.frontier "${study[@]}" --audit
```

首次运行按主机承载能力选 1 到 3 个并行分组。3 个分组可同时处理 9 个开发折，每折最多 3 个直方图线程。只可按原协议恢复，动作已预留但无回执时须先核查。重放用相同环境、清单和输入重新拟合并逐行比较，同时用独立计分实现校验。保存并独立核对首轮报告摘要 PIN9 后，可做补充实验。

```bash
next=(--train "$TRAIN" --snapshot "$SNAPSHOT" --prior "$OUT/study/final/report.json"
      --prior-sha256 "$PIN9" --output "$OUT/refinement" --workers 3)
python -m core.research.kaggle.frontier_refine "${next[@]}"
python -m core.research.kaggle.frontier_refine "${next[@]}" --audit
```

## 方法检索

只读查询同场公开 Notebook，按得票取前 60 条。在引用名中优先匹配浅树、编码、初始预测和融合等词，最多静态检查 14 份公开源码。记录作者和作品标识、版本、摘要及方法关键词。只将至少两个作者且至少两份不同源码支持的信号传给实验。源码与 Notebook 输出不进入训练，不执行第三方代码。检索可能漏掉标题未命中的方法，代码关键词也可能误判，支持数只能用作选择实验方向的依据。清单未覆盖浅树、编码、初始预测和融合时停止。频数、数位和交互信号决定首轮对应特征是否启用。

设计参考包括 [逐值编码与小树](https://www.kaggle.com/code/megayak/s6e12-per-value-te-glm-boosted-shallow-trees)、[逻辑回归初始预测](https://www.kaggle.com/code/youssefsalemishere/s6e12-single-xgboost-lr-margins-lb-0-83853)、[浅树和内层编码](https://www.kaggle.com/code/najiama/pure-lightgbm-cv-0-83660-lb-0-83813) 和 [同场选手实验记录](https://www.ajuarez93.com/competitions/playground-s6e12)。固定交互的灵感来自公开的同场研究，可能受他人对同一训练表的分析影响。未使用任何第三方预测、模型文件、测试集或排行榜反馈拟合。

## 首轮方案

| 标识 | 模型与对照 |
| --- | --- |
| tree | 27 个原始字段上的三层直方图梯度提升树 |
| value | 逐值、整数部分、小数位、收入片段经内层交叉拟合，之后作正则化逻辑回归 |
| interactions | 在 value 上加入 10 个业务字段组合 |
| additive | 逐值加性模型，按分组残差更新 |
| joint_gam | 用固定交互修正 additive |
| cold / offset | 同一两层小树预算，分别从常数和 interactions 的初始预测出发 |
| rich | 在 offset 基础上增加交叉拟合的编码和训练频数 |
| equal / stack | 对数几率等权融合或非负、权重和为一的正则化对数损失融合 |

每次外层拟合只接收该折训练标签。内层五份按相同特征行分组，目标编码排除所在内折的标签、计数及先验。验证行使用外层训练统计，未见类别回退至先验。频数按外层训练行计算。特征交互、初始预测和额外特征分别有配对对照。

在各组开发折外预测上训练融合权重。先按开发 AUC 选方案，若加权融合与最高分相差不超过 0.00001 则优先融合。开发分包含拟合融合权重的乐观偏差，只看全部选择锁定后的留出分评价。主对照为 P8 的 classic 路径。报告中保留 P8 完整方案、最佳单模型及配对差值。

## 补充实验

新增稀疏逐值逻辑回归，使用二阶迭代和 320 的 L2 惩罚，让低频值向分箱和整数部分提供的共同趋势收缩。再枚举所有字段对，按两半训练残差在同一格内的乘积、结合有效样本量排序。最多取 20 个正向候选作修正，第三条路径继续用三层树拟合残差。该筛选使用训练内残差，是否值得保留由外层开发折判断。

保留首轮八列折外预测，与三列新预测重新拟合权重。开发折外 AUC 提升严格超过 0.00001 且至少两折胜出才替换该组首轮选择。所有分组共用一道封存步骤。首轮结果已经观察过，补充实验属于探索。三个划分的样本重叠，不合并置信区间，不将离线 AUC 换算成榜单排名。
