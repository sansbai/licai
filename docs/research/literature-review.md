# 资金交易网络团伙检测文献综述

> 调研日期：2026-12-15
> 引用规则：本文只收录在检索结果中**实际找到**的文献（arXiv / 会议论文集 / 期刊官网 / 出版社页面 / 官方网站）。每条给出作者、标题、年份，以及 arXiv ID / DOI / 会议+年份之一。无法确证存在的条目一律放进第 8 节「待核实」，不进入正文结论。

---

## 摘要

本综述围绕「银行流水 CSV → 按强度排序的线索清单」这一需求，覆盖五个方向：洗钱形态的形式化定义、团伙检测的图方法与指标、快进快出/拆分交易/时间同步的文献依据、中国帮信罪与跑分平台的实证研究、公开基准数据集。

**主要结论**：

1. fan-out / fan-in / gather-scatter / scatter-gather / cycle / random / bipartite / stack 这八种形态的**权威形式化定义出自 Altman et al. (NeurIPS 2023)**，它明说这套清单**继承自 Suzumura & Kanezashi 的 AMLSim**。AMLSim 本身只有 GitHub 仓库和 `@misc` 引用，**没有找到同行评议的原始论文**给出这八种形态的定义——这是本领域一个真实的引用断层。
2. 「快进快出」有文献依据，但**只有定性描述，没有可移植的阈值**：CubeFlow (Sun et al. 2021) 把 "Fast in and Fast out" 和 "Zero out middle accounts" 写成三条洗钱特征之一，但没给分钟/小时数；Starnini et al. (2021) 给的是「全部交易落在 ΔT 天窗口内、源→中间早于中间→汇」这种**结构性**约束，也没给 ΔT 的取值（正文只用「至多 20 个账户」）。
3. 「拆分交易 / structuring」有**法律**定义（美国 $10,000 CTR 阈值，Welling 1989/1993）和**中国监管**阈值（人民银行令〔2016〕第3号第五条），但学术界的检测方法都把阈值当**未知量**去反推。Jensen, Ferwerda & Wewer (2025) 在一家丹麦系统重要性银行的真实数据上**没有发现任何 smurfing 证据**——这是一个重要的负面结果。
4. 「夜间交易」「整数金额」「备注敏感词」三条：**没有找到同行评议的 AML 文献给出判定条件**。能找到的只有中国人民银行反洗钱局的《可疑交易类型和识别点对照表》（监管文件，非论文）和一份未同行评议的预印本（CrimRxiv 2025）。
5. **对电诈场景最贴切的官方特征清单不是上面那份对照表，而是央行《关于加强支付结算管理 防范电信网络新型违法犯罪有关事项的通知》附件 1**（复核时补入，原综述遗漏）。对照表是 2012 年洗钱类型分析试点产物，主要覆盖地下钱庄、腐败、毒品、走私；该通知是专门针对电信网络新型违法犯罪发的，**转账交易环节列出 14 项特征**，其中第(十三)项「不同主体账户使用同一 IP 或 MAC 地址」是「同伙」最硬的技术证据。见 3.5。
6. **中国帮信罪/跑分方向基本空白**：检索到的中文文献几乎全是法学/司法实务文章（检察院、法院、期刊），统计对象是「案件数、被告人学历、支付结算金额量级」，**没有一篇给出可供算法复现的资金流转特征（如时间窗、金额分布、拓扑指标）**。唯一找到的基于中国真实交易数据的量化研究是上海财经大学学报上一篇 2003–2007 年外汇账户数据的贝叶斯分类论文。
7. **但存在一个几乎同构的既有实务方案**：义乌市检察院 2022 年搭建的「两卡」犯罪 AFTER 数字监督模型，用金额、频率、门槛、列举、报告五步筛查，把一起 500 余万诈骗案的 **80 余个涉案账户收敛到 12 个立案**。这是本项目需求的最接近先例，见 4.2。

**最重要的缺口**：本项目要输出的「线索强度排序」缺少可验证的**排序评价指标**文献。AML 论文普遍用少数类 F1 / Precision / Recall / PR 曲线（Altman 2023），预算受限场景下最近出现了 yield@budget（Malik 2026 预印本），但 **Precision@K 在 AML 文献中未找到直接依据**。

---

## 1. 洗钱/欺诈形态的定义与出处

### 1.1 八种形态的形式化定义

出处：**Altman, E., Blanuša, J., von Niederhäusern, L., Egressy, B., Anghel, A., & Atasu, K. (2023). Realistic Synthetic Financial Transactions for Anti-Money Laundering Models. NeurIPS 2023 Datasets and Benchmarks Track. arXiv:2306.16424 / DOI 10.52202/075280-1300**，第 3.2 节 "AML Patterns"。

原文（逐字摘自 arXiv:2306.16424v3 HTML 版）：

| 形态 | 原文定义 | 可用图指标 |
|---|---|---|
| **Fan-out** | "a fan-out pattern of vertex v ... is defined by the outgoing edges of v connecting v to at least k ≥ 2 different vertices" | 出度 `d⁺(v)`，限定在时间窗内的**不同**下游对手数 |
| **Fan-in** | "for a fan-in pattern ... v is connected to k ≥ 2 different vertices via incoming edges" | 入度 `d⁻(v)`，时间窗内不同上游对手数 |
| **Gather-scatter** | "combines a fan-in pattern with a fan-out pattern of the same vertex" | 同一节点同时高入度 + 高出度 |
| **Scatter-gather** | "A fan-out pattern of a vertex v and a fan-in pattern of a vertex u form a scatter-gather pattern if the fan-out and the fan-in patterns connect vertices v and u, respectively, to the same set of intermediate vertices" | 存在中间层 M 使 `out(v) ∩ in(u) ⊇ M`，`\|M\| ≥ 2` |
| **Cycle（简单环）** | "a sequence of edges that starts and ends with the same vertex and visits other vertices at most once" | 有向简单环枚举（Johnson / Read-Tarjan 算法，见 Blanuša, Ienne & Atasu, SPAA 2022） |
| **Random** | "similar to the cycle pattern ... except with random funds are not returned to their original account ... random can be viewed as a random walk among accounts owned or controlled" | 时序随机游走，无拓扑闭合 |
| **Bipartite** | "moves funds from a set of input accounts to a set of output accounts" | 二部图诱导子图 / 双团（biclique） |
| **Stack** | "extends the bipartite pattern by adding an additional bipartite layer" | 多层二部图，路径深度 ≥ 3 |

关键补充（原文）："In these cases, as with all the laundering patterns, **the laundering entity owns or controls all accounts (nodes) used**." —— 即这八种形态假设**同一实控人控制全部参与账户**。这一点对本项目很关键：形态本身不证明「同伙」，它证明的是「同一控制人」。

**溯源断层**：Altman et al. 明确写 "In their AMLSim generator, Suzumura and Kanezashi introduced a set of 8 patterns commonly used in money laundering"。AMLSim 的唯一可引用条目是：
> Suzumura, T., & Kanezashi, H. (2021). *Anti-Money Laundering Datasets: InPlusLab Anti-Money Laundering Data*. https://github.com/IBM/AMLSim （`@misc`，GitHub 仓库，**非同行评议**）

**没有找到**任何一篇同行评议论文首次定义这八种形态。2026 年的 LAS-GNN 论文（ACM, DOI 10.1145/3768292.3770410）在引言里同样只写 "Suzumura and Kanezashi introduced a set of common money laundering motifs"。**结论：引用这八种形态时，唯一可用的正式出处是 Altman et al. 2023；溯源到 AMLSim 时必须标注为软件仓库而非论文。**

### 1.2 「smurfing」的结构化定义（另一条独立脉络）

出处：**Starnini, M., Tsourakakis, C. E., Zamanipour, M., Panisson, A., Allasia, W., Fornasiero, M., Li Puma, L., Ricci, V., Ronchiadin, S., Ugrinoska, A., Varetto, M., & Moncalvo, D. (2021). Smurf-Based Anti-money Laundering in Time-Evolving Transaction Networks. ECML PKDD 2021, LNCS, pp. 171–186. DOI 10.1007/978-3-030-86514-6_11**

原文 Problem 1（逐字）：

> "Given a time-evolving transaction network, find all motifs of type 1 and type 2, that involve **at least 3 nodes, and at most k nodes**, and **all transactions take place within a time window of ΔT days**."

以及前置约束（逐字）：

> "edges whose weight is less than a certain threshold are removed, nodes with in-degree and out-degree above a certain threshold are removed."

**可引用的具体数值**（该文 Table 2 / 正文，真实意大利 Intesa Sanpaolo 数据，6 个月、1.8 亿笔交易、3100 万账户）：

- 账户数上限：motif 涉及 "few bank accounts (**less than 20 in total**)"
- 最小节点数：**≥ 3**
- 度过滤：原文举例 "nodes with in- or out-degree **above 50** are just 0.2% of the transaction network, these account for almost 50% of edges" —— 即**高出度/高入度节点被当作正常账户剔除**，这与「度数高 = 可疑」的直觉**相反**，是本项目必须注意的反直觉结论。
- 时间顺序：源→中间 的交易**通常**早于 中间→汇，允许 "some asynchrony"

**注意**：论文正文**没有给出 ΔT 的具体取值**，也**没有给出最小金额阈值**的具体数字。这两项是缺失的。

### 1.3 形态与「时间窗口」：唯一可引用的工程取值

出处：Altman et al. 2023 附录（Graph Feature Preprocessor 配置，逐字）：

> "We set the GFP to use a **time window of six hours for scatter-gather patterns** and a **time window of one day for the rest** of the graph-based features."
> "The GFP is configured to generate features based on scatter-gather patterns, temporal cycles, **simple cycles of length up to 10**, and vertex statistics."

来源论文：**Blanuša, J., Cravero Baraja, M., Anghel, A., von Niederhäusern, L., Altman, E., Pozidis, H., & Atasu, K. (2024). Graph Feature Preprocessor: Real-time Subgraph-based Feature Extraction for Financial Crime Detection. ACM ICAIF '24, pp. 222–230. DOI 10.1145/3677052.3698674 / arXiv:2402.08593**

⚠️ **这是 IBM 工程实现的超参数，不是经过验证的最优判定条件**。引用时必须写明「工程默认值」而非「文献阈值」。

---

## 2. 团伙检测方法与图指标

### 2.1 基础图指标的出处

| 指标 | 原始出处 | 备注 |
|---|---|---|
| 介数中心性（betweenness centrality） | **Freeman, L. C. (1977). A set of measures of centrality based on betweenness. *Sociometry*, 40(1), 35–41. DOI 10.2307/3033543** | 第一个正式定义；度量「节点落在他人最短路径上的程度」，在资金网络里对应「通道/跳板」 |
| PageRank | **Brin, S., & Page, L. (1998). The anatomy of a large-scale hypertextual Web search engine. *Computer Networks and ISDN Systems*, 30(1–7), 107–117. DOI 10.1016/S0169-7552(98)00110-X** | 原文阻尼系数 d 通常取 0.85 |
| Louvain 社区发现 | **Blondel, V. D., Guillaume, J.-L., Lambiotte, R., & Lefebvre, E. (2008). Fast unfolding of communities in large networks. *Journal of Statistical Mechanics: Theory and Experiment*, 2008(10), P10008. DOI 10.1088/1742-5468/2008/10/P10008 / arXiv:0803.0476** | 模块度优化启发式，线性时间 |
| Infomap | Rosvall, M., & Bergstrom, C. T. (2008). Maps of random walks on complex networks reveal community structure. *PNAS*, 105(4), 1118–1123. | ⚠️ **仅在二手来源的参考文献列表中确认**，未核到一手页面。见第 8 节 |
| 度中心性 | 无单一原始出处（Freeman 1977 同文也讨论 degree centrality，但 degree 作为图论基本量更早） | 建议引用 Freeman 1977 |

### 2.2 金融交易网络上做团伙/环检测的标准方法

| 方法 | 论文 | 核心思想 | 局限 |
|---|---|---|---|
| **FlowScope** | **Li, X., Liu, S., Li, Z., Han, X., Shi, C., Hooi, B., Huang, H., & Cheng, X. (2020). FlowScope: Spotting Money Laundering Based on Graphs. *AAAI 2020*, 34(04), 4731–4738.** | 把交易建模为三部/多部图（源-中间-汇），最大化「资金流量密度」，而非稠密子图密度；给出欺诈者能转移而不被发现的金额理论界 | 不考虑时间顺序；中间账户进出差额作为异常分 |
| **AutoAudit** | **Lee, M.-C., Zhao, Y., Wang, A., Liang, P. J., Akoglu, L., Tseng, V. S., & Faloutsos, C. (2020). AutoAudit: Mining Accounting and Time-Evolving Graphs. *IEEE Big Data 2020*, pp. 950–956. DOI 10.1109/BigData50022.2020.9378346 / arXiv:2011.00447** | AA-SMURF：邻接矩阵重排 + 最小描述长度，无参数无监督检测 smurfing 块；声称在真实数据上抓出近 100% 注入的洗钱交易 | 依赖注入模式；原文数据集为会计数据 254 节点 / 285,298 边、Czech Financial 11,374 节点、Enron |
| **SMoTeF** | **Shadrooh, S., & Nørvåg, K. (2024). SMoTeF: Smurf money laundering detection using temporal order and flow analysis. *Applied Intelligence*, 54, 7461–7478. DOI 10.1007/s10489-024-05545-4** | 在既有图方法之上加两步：**时序约束** + **最大时序流**，把非欺诈的 smurf-like 模式筛掉，显著降低假阳性 | 仍需先跑一个图方法做候选提取 |
| **CubeFlow** | **Sun, X., Zhang, J., Zhao, Q., Liu, S., Chen, J., Zhuang, R., Shen, H., & Cheng, X. (2021). CubeFlow: Money Laundering Detection with Coupled Tensors. arXiv:2103.12411**（作者主页 PDF 文件名标注 PAKDD 2021） | 两个耦合张量 P(X,Y,…)、Q(Y,Z,…) + 多属性度量，同时最大化密度并要求中间账户满足 zero-out / fast-in-and-fast-out | 需调参；实验含注入数据 |
| **PSA@R / No Smurfs** | **Zhdanova, M., Repp, J., Rieke, R., Gaber, C., & Hemery, B. (2014). No Smurfs: Revealing Fraud Chains in Mobile Money Transfers. *ARES 2014*, pp. 11–20. DOI 10.1109/ARES.2014.10** | 基于过程模型（PSA@R）的运行时异常检测；除图结构外还用「账户进出金额差」找钱骡 | 模拟数据（10,000 用户 / 约 46 万笔交易），报告 precision 99.81% / recall 90.18% |
| **社区异常检测（混币）** | **Prado-Romero, M. A., Doerr, C., & Gago-Alonso, A. (2018). Discovering Bitcoin Mixing Using Anomaly Detection. *CIARP 2017*, LNCS 10657, pp. 534–541. DOI 10.1007/978-3-319-75193-1_64** | 先做社区发现，再用「节点跨社区连接数 vs 同社区其他节点」的离群分识别混币服务 | 比特币场景；异常分是相对量，无绝对阈值 |
| **综述** | **Chen, Z., Khoa, L. D. V., Teoh, E. N., Nazir, A., Karuppiah, E. K., & Lam, K. S. (2018). Machine learning techniques for anti-money laundering (AML) solutions in suspicious transaction detection: a review. *Knowledge and Information Systems*, 57(2), 245–285. DOI 10.1007/s10115-017-1144-z** | 把 AML 方法分为 typology / link analysis / behavioural modelling / risk scoring / anomaly detection / geographic capability 六类 | 2018 年综述，早于 GNN 主流化 |

### 2.3 标准评价指标

**AML 领域实际用什么**（Altman et al. 2023，逐字）：

> "As our proposed datasets are naturally very imbalanced, **traditional metrics like accuracy do not provide a reliable measure** of model performance. In this context, we have chosen to emphasize the **F1 score for the minority class**."
> "Precision evaluates the accuracy of laundering predictions, recall measures the model's ability to identify all laundering instances, while the F1 score is the harmonic mean of precision and recall."

即：**少数类 F1 + Precision + Recall + PR 曲线**是当前 AML 基准的默认指标。

**GARG-AML 综述**（arXiv:2506.04292）对既有工作的批评（逐字）：

> "Additionally, in most papers, evaluation and comparison is limited to **threshold-dependent metrics like precision, recall and F1**."

该文自己用 **AUC-ROC、AUC-PR、Rank**。

**预算受限场景**（最接近本项目「按强度排序的线索清单」的指标）：

> **Malik, A. (2026). Do Transaction-Level and Actor-Level AML Queues Agree? An Empirical Evaluation of Granularity Effects on the Elliptic++ Graph. arXiv:2604.23494**
> 提出 **yield@budget**、burden decomposition、case fragmentation 三项「预算受限调查队列」指标，指出标准分类指标（AUROC、F1、PR）无法反映「相同预算下调查的是谁」。在 Elliptic++ 上 1% 审查预算下，交易级与地址级队列的 Jaccard 重叠仅 0.374。
> ⚠️ **预印本，单作者，未同行评议**。

**Precision@K**：**未找到 AML 文献中的直接依据**。检索到的 AML 论文一律用 PR 曲线 / F1 / yield@budget。若本系统要用 Precision@K，需引用推荐系统或信息检索领域的通用定义（本次未检索），不能声称有 AML 文献支持。

---

## 3. 快进快出、拆分交易、时间同步的文献依据

### 3.1 快进快出（pass-through / fast-in-fast-out）

**有文献依据，但只有定性定义，没有可直接移植的阈值。**

**(a) CubeFlow 的三条洗钱特征**（Sun et al. 2021，逐字）：

> "**Zero out middle accounts**: The role of middle accounts can be regarded as a bridge in ML: only a small amount of balance will be kept in these accounts for the sake of camouflage, most of the received money will be transferred out."
> "**Fast in and Fast out**: To reduce banks' attention, 'dirty money' is always divided into multiple parts and transferred through the middle accounts one by one. The 'transfer', which means a part of fund is transferred in and out of a middle account, **is usually done within a very short time interval**."

问题形式化（逐字）："for each middle account, the money transfers satisfy **zero-out and fast-in-and-fast-out** characteristics."

⚠️ **"very short time interval" 没有给数值。** 论文实验里为了满足该特征，只是"randomly choose the time from **one time bin** for all edges connected with the same middle account"——即把同一个中间账户的进出边塞进同一个时间桶，这是实验构造，不是判定阈值。

**(b) Pass-through templates**（形式化程度最高的一篇）：

> **Climaco, P. (2026). An Interpretable Approach to Money Laundering Detection in Transaction Graphs using Pass-Through Templates. arXiv:2609.20737**
> "We define pass-through templates, a class of transaction graphs whose structure is indicative of a specific layering pattern in which **entities receive funds and rapidly forward them**."
> 匹配问题建模为「入边与出边的最大基数最大权匹配」，相容性由 **资产、时序、金额** 三者决定，用 Edmonds blossom 算法求解。
> **可引用的具体数值**：金额相容性用了 **99% 相似度容忍度**（"the remaining 906 (25.81%) satisfy the **99% similarity tolerance** without being exactly equal"）；在以太坊上识别出 283 个实例，其中 74.19% 的进出金额**完全相等**。
> ⚠️ **预印本，单作者，未同行评议；场景是以太坊稳定币，不是银行流水。**

**(c) 中国监管口径（可引用为一手依据，但不是论文）**：

> **中国人民银行反洗钱局《可疑交易类型和识别点对照表（银行业参考版）》**（pbc.gov.cn 附件 2，参考了公安部经济犯罪资金交易模型、中国反洗钱监测分析中心可疑交易分类标准等）
> - 地下钱庄（非法汇兑型）："●速度：**资金快进快出，当日不留或少留余额**。"
> - 地下钱庄（非法结算型）："●网银交易：**快进快出，1 分钟左右完成交易**，日交易几十笔甚至上百笔。"；"●超规模交易：公司账户突然大进大出（如日交易量在百万元甚至千万元），**每天不留余额或余额很少（有时余额与日交易额呈固定比例 1‰-4‰左右）**。"
> - 集资类："●方式：**资金快进快出现象明显**。……账面余额基本为零或极小。"；"中转账户'**快进快出、频繁收付**'。"
> - 套现类："●过渡性：账户收付交易频繁，**资金快进快出，过渡性质明显**。"
> - 诈骗类："●迅速提现：转入资金迅速通过网银转出或提取现金，**账户不留余额**。"

**这是本次调研中找到的、唯一给出具体数值（1 分钟左右、余额比 1‰–4‰）的权威文件**，且是监管口径而非学术论文。

**(d) 司法实务文章**：
> 《"两卡"型帮助信息网络犯罪活动罪法律适用问题探析》，法治网（legaldaily.com.cn）2021-12-20："网络犯罪的资金一般会呈现出两个特点，一是**在相关账户内快速进出**，二是**在特定时间（如夜间或某个专门时间段）流动性较大**。"
> ⚠️ 实务文章，非同行评议。

**(e) 存在但不可靠**：arXiv:2606.17555（An AI Security Agent for Banking，2026 预印本）给出 pass-through ratio 定义 `amount_out_48h / amount_in_48h`，并称钱骡账户 `r ∈ [0.85, 1.05]`、分层 `r ∈ [0.30, 2.00]`。**该数值无出处、无验证，仅为预印本自述，不建议引用为阈值依据。**

### 3.2 拆分交易 / 结构化交易（structuring / smurfing）

**(a) 法律定义与阈值（有明确数值）**：

> **Welling, S. N. (1989). Smurfs, Money Laundering, and the Federal Criminal Law: The Crime of Structuring Transactions. *University of Florida Law Review*, 41, 287.**（law review，Florida Law Review 官网可下载）
> **Welling, S. N. (1993). Money Laundering: The Anti-Structuring Laws. *Alabama Law Review*, 44(3), 787–799.**（University of Kentucky UKnowledge 全文可得）
> 逐字："Several money laundering laws do not apply until the amount of money involved exceeds **$10,000**. ... Launderers have responded to these laws in part by '**structuring**' their transactions—**breaking them up so the amount involved in each transaction is less than $10,000**."

⚠️ 这是**美国法**的 CTR 阈值（31 U.S.C. § 5313 / 31 CFR 1010.311），**不适用于中国**。

**(b) 中国监管阈值（一手依据）**：

> **中国人民银行令〔2016〕第3号《金融机构大额交易和可疑交易报告管理办法》**（2016-12-28 发布，2017-07-01 施行，pbc.gov.cn 全文）
> 第五条大额交易报告标准（逐字）：
> - "（一）当日单笔或者累计交易**人民币 5 万元以上**（含 5 万元）、外币等值 **1 万美元以上**……的现金缴存、现金支取……及其他形式的现金收支。"
> - "（二）**非自然人**客户银行账户与其他的银行账户发生当日单笔或者累计交易**人民币 200 万元以上**……的款项划转。"
> - "（三）**自然人**客户银行账户与其他的银行账户发生当日单笔或者累计交易**人民币 50 万元以上**……的**境内**款项划转。"
> - "（四）自然人客户银行账户……当日单笔或者累计交易**人民币 20 万元以上**……的**跨境**款项划转。"
> - "累计交易金额**以客户为单位，按资金收入或者支出单边累计计算**并报告。"
>
> 第十一条："金融机构发现或者有合理理由怀疑……与洗钱、恐怖融资等犯罪活动相关的，**不论所涉资金金额或者资产价值大小**，应当提交可疑交易报告。"

**对本项目的直接含义**：中国的报告门槛是 5 万/20 万/50 万/200 万（按客户单边累计），**不是美国的 1 万美元**。任何「接近 1 万美元即拆分」的规则对中国流水不成立。

**(c) 监管文件中的拆分识别点**（人民银行《可疑交易类型和识别点对照表》，逐字）：
- 地下钱庄："●规避：交易金额或形式规避反洗钱监测或其他措施（如**频繁出现低于报告标准的特殊金额**）。"
- 腐败类："●结构性操作：**故意分拆资金**，避免受到关注。"
- 诈骗类："●结构性交易：个别账户频繁发生交易，资金多为'**分散转入、集中转出或集中转入、分散转出**'。"
- 集资类："●分工：账户分工明显，收款账户'分散转入、集中转出'；中转账户'快进快出、频繁收付'；返款账户'集中转入、分散转出'。"

**(d) 学术检测方法把阈值当未知量（重要方法论启示）**：

> **Jensen, R. I. T., Ferwerda, J., & Wewer, C. R. (2025). Searching for Smurfs: Testing if Money Launderers Know Alert Thresholds. *Journal of Quantitative Criminology*, 42(2), 213–226. DOI 10.1007/s10940-025-09617-7**（Open Access）
> 方法：比较观测交易分布与用高次多项式估计的反事实分布；依赖两个假设 "(i) smurfing is unfeasible for the very largest financial transactions and (ii) money launderers have incentives to make smurfed transactions **close to the thresholds**"。
> 结果（逐字）："On the real transaction data, we find **no evidence of smurfing** and, thus, **no evidence of leaked thresholds**."
> 模拟灵敏度：当全部交易中有 **0.1–0.5%** 受 smurfing 影响时方法即可检出。

**这是本次调研最重要的负面结果**：一家丹麦系统重要性银行的真实数据上**没有发现拆分交易**。它说明「金额聚集在阈值下方」这条规则在真实银行数据上可能**基本不触发**，作为强规则风险很高。

**(e) 整数拆分建模**：
> **Koelbing, M., Kieseberg, K., Çulha, C., Garn, B., Simos, D. E., et al. (2024). Modelling smurfing patterns in cryptocurrencies with integer partitions. *IET Blockchain*. DOI 10.1049/blc2.12087**
> 用整数分拆对拆分金额组合建模，考虑洗钱阈值约束；案例含 Upbit hack。

### 3.3 时间同步的转账

**(a) Starnini et al. 2021（见 1.2）**：全部交易落在 **ΔT 天**窗口内；源→中间 通常早于 中间→汇，允许 some asynchrony。**ΔT 取值未给出。**

**(b) SMoTeF**（Shadrooh & Nørvåg 2024）：核心是在候选 smurf 模式上检验 **temporal order（时序约束）** 与 **maximum temporal flow（最大时序流）**，以剔除时序上不成立的假阳性。

**(c) Altman et al. 2023 的 GFP 配置**：scatter-gather 用 **6 小时**窗口，其余图特征用 **1 天**窗口。⚠️ 工程默认值，非验证阈值。

**(d) 中国监管文件中的时间特征**（人民银行《可疑交易类型和识别点对照表》，逐字）：
- 地下钱庄："●间歇性：同一账户的交易往往分时间进行，**集中交易几天后暂停几天**。"
- 毒品犯罪："●规律：毒、人、钱相分离，**交易时间上有一定关联性和规律性**。一类涉毒人群为长期固定购买，**间隔时间相对规律（如每周、每半月交易一次）**"；"●交易时间：通过 ATM 交易的时间较为异常，**多为午夜或凌晨**。"
- 传销类："●返利：网站给客户返钱时间较为固定（如**在凌晨 1 点到 3 点之间**），返钱数量与入会费之间的比例大概固定。"

**(e) 学术文献中的时间特征**（唯一找到的一篇同行评议 AML 论文）：

> **Lokanan, M. (2022). Predicting Money Laundering Using Machine Learning and Artificial Neural Networks Algorithms in Banks. *Journal of Applied Security Research*. DOI 10.1080/19361610.2022.2114744**
> 逐字（摘要）："Fraudsters prefer to launder funds in the **early hours, morning** followed by the business day's afternoon time intervals."
> ⚠️ 数据是中东银行「已标记为洗钱的交易」的**模拟数据**，不是真实案件流水；且结论方向与监管文件的「午夜/凌晨」**不一致**（该文说清晨）。**两条证据互相矛盾，说明「夜间交易」这条规则缺乏稳健依据。**

### 3.4 明确「未找到文献依据」的规则

| 规则 | 结论 |
|---|---|
| **整数金额 / 整百整万金额** | **未找到同行评议 AML 文献给出判定条件或阈值。** 仅有：① 人民银行《可疑交易类型和识别点对照表》——"资金起点往往为整数或吉利数（8.8 万等）"（腐败类）、"以整数交易为主"（套现类）、"金额为某一特定金额的倍数"（传销类），**监管文件，非论文，且未给量化标准**；② **Frank, R., & Gonzales Burnside, A. R. (2025). Detecting Money Laundering: Exploratory Anomaly Detection of Money Laundering Typologies from FINTRAC Disclosures. *CrimRxiv*. DOI 10.21428/cb6ab371.54bdd279** —— 预印本、**未同行评议**，回归中 "round dollar transaction" 系数 b = −0.52 (SE .22, p<.05)，方向为负；③ 反向证据：**Cong, L. W., Li, X., Tang, K., & Yang, Y. (2021). Crypto Wash Trading. arXiv:2108.10984** —— "round trades constitute around **30% of total trades on regulated crypto exchanges**"，即**合规市场本身就有大量整数金额**；④ **The round-dollar signature: round-number clustering in stablecoin transfer amounts. *Applied Economics Letters*. DOI 10.1080/13504851.2026.2770819** —— "Round amounts **do not consistently distinguish** payment-related transfers"。**结论：整数金额作为独立规则缺乏依据，只能作为辅助特征。** |
| **夜间交易** | **未找到同行评议 AML 文献给出可用的时间窗定义。** 仅有监管文件（"多为午夜或凌晨"、"凌晨 1 点到 3 点"）和 Lokanan 2022（结论相反）。见 3.3(e)。 |
| **敏感备注 / 交易附言关键词** | **完全未找到文献依据。** 检索到的唯一相关材料是 SAS 厂商白皮书 **Cook, A., & Herron, B. (2018). Harvesting Unstructured Data to Reduce Anti-Money Laundering (AML) Compliance Risk. *SAS Global Forum 2018*, Paper SAS2225-2018** —— 讨论用文本分析处理 wire messages / transaction review memos / SAR 叙述，**是厂商白皮书，不是研究论文，且没有给出任何关键词清单或判定规则**。**结论：这条规则必须删除或降级为纯人工复核提示。** |
| **Precision@K 作为排序评价指标** | **未找到 AML 文献中的直接依据。** 见 2.3。 |

### 3.5 央行针对电诈的可疑交易特征清单（复核时补入）

**这是本次调研中与本项目场景最贴切的官方文件**，重要性高于 3.1(c) 的《可疑交易类型和识别点对照表》——后者是 2012 年洗钱类型分析试点产物，覆盖的是地下钱庄、腐败、毒品、走私；本文件是专门针对**电信网络新型违法犯罪**发的。

> **中国人民银行《关于加强支付结算管理 防范电信网络新型违法犯罪有关事项的通知》附件 1**（发布于 2016 年，正文含「2016 年 11 月 30 日前」「2017 年 3 月 31 日前」等期限）
> https://www.pbc.gov.cn/goutongjiaoliu/113456/113469/2025092212544083008/index.html
> ⚠️ **文号未核**（见第 8 节）。文件正文与附件特征清单已从该页面逐字核对。

**转账交易环节 14 项可疑特征（逐字）：**

| # | 特征 |
|---|---|
| (一) | 资金**集中转入、分散转出**，尤其是资金汇往多个地区且汇款人看似无关联 |
| (二) | 资金**分散转入、集中转出**，尤其是资金来源于多个地区，汇款人看似无关联且多为单次交易 |
| (三) | 账户资金**快进快出、过渡性质明显**，尤其是资金在极短时间内通过多个账户划转 |
| (四) | 账户**无余额或余额相对于交易额比例较低** |
| (五) | 账户交易笔数短期内明显增多 |
| (六) | 存在**构造性资金交易**，意图规避限额交易 |
| (七) | 跨行收款并跨行转账 |
| (八) | 账户在发生**小额试探性交易**后即出现频繁或大额交易 |
| (九) | 长期未使用的账户突然发生频繁或大额交易 |
| (十) | 账户短期内发生频繁或大额交易后**突然停止使用** |
| (十一) | 机构账户资金交易与其经营范围、规模明显不符 |
| (十二) | 同一主体在极短时间内在境内不同地区或在境内、境外发生资金业务 |
| (十三) | **不同主体账户使用同一 IP 或 MAC 地址**，尤其是 IP 地址涉及境外地区 |
| (十四) | 账户交易多为网银、自助柜员机等非柜面交易方式 |

**取现交易环节**（2 项）：银行卡在境外自助设备上按取现标准限额频繁支取现金；境内同一自助设备在极短时间内集中发生多张银行卡（尤其异地卡或他行卡）连续按取现标准限额频繁支取。

**对本项目的三点直接含义：**

1. **第(十三)项是「同伙」最硬的技术证据**，且是监管认定特征。它不依赖资金金额，而依赖**设备指纹**——两个账户从同一台设备操作，比「共同对手方」强得多。本项目当前的表结构**没有 IP / MAC 字段**，这是必须补的数据项。
2. **(一)(二)(三)四项组合就是完整的跑分形态**：分散转入集中转出（归集）、快进快出、无余额。这与 Altman 2023 的 fan-in / fan-out / zero-out 在结构上一致，但**监管文件给出了中文语境下的官方表述**，可直接写进报告。
3. **该文件同时要求银行建立可疑交易监测模型**（第十六条），说明这类模型在银行业是强制性的——本项目做的东西在体系里不是孤立的。

---


## 4. 中国帮信罪 / 跑分案件资金特征的实证研究

**总体结论：这是本调研中最大的空白。** 检索到的中文文献绝大多数是法学/司法实务文章，统计口径是「案件数、被告人数、学历、职业、支付结算金额量级、违法所得」，**没有任何一篇给出可供算法复现的资金流转特征**（时间窗长度、金额分布、对手数量分布、拓扑指标）。

### 4.1 找到的文献（按证据强度排序）

**(a) 检察院实务调研（有一手案件统计，但无资金特征）**

> **《支付结算型信息网络犯罪帮助行为的实证分析——以 J 省 F 市人民检察院办案实践为例》**
> 来源：新余市人民检察院 / 安福县人民检察院网站 PDF（xinyu.jcy.gov.cn、jxanfu.jcy.gov.cn）
> 可引用数据（逐字）：
> - "2020 年 1 月至 2022 年 5 月，J 省 F 市人民检察院受理审查起诉帮助信息网络犯罪活动案件 **75 件**中，结算金额高于 1200 万元的案件 7 件，600 万元至 1200 万元的案件 22 件，200 万元至 600 万元的案件 35 件，低于 200 万元的案件 11 件"
> - "行为人多是以**每张 200 元至 1200 元不等**价格出租、出售银行卡获利或以**转账金额的 8‰ 左右**获取报酬"
> - 跑分平台角色三分：**跑分平台 / 跑分客（代收款人）/ 实际收款人**；"跑分客不掌握具体使用收款码的行为人、最终资金去向的任何信息"
> - 上游犯罪构成：75 件中网络诈骗 68 件、赌博 5 件
> ⚠️ **实务调研文章，作者与发表刊物未核到（PDF 无署名），非同行评议。**

**(b) 法学实证研究（有大样本裁判文书统计）**

> **刘树德、江珞伊：《帮信罪之"犯罪"认定的司法困境与出路》**（中国社会科学院大学学报编辑部 PDF，xbbjb.ucass.edu.cn）
> 方法："在中国裁判文书网中……共检索到 **47266 份**文书，从中随机抽取 **1000 份**，其中涉'两卡'的文书共 **839 份**"
> 逐字："仅 21.69% 的样本对上游网络犯罪行为的性质、卡或账户中被害人直接或间接转入的涉犯罪金额等进行说明"
> ⚠️ 法学论文，统计对象是**裁判文书说理质量**，不是资金流转模式。

> **佟泽鸿、夏伟、杜宣：《罪刑法定原则视角下帮信罪的实证分析与限缩适用》**（法信数据库载为《检察实践》2023 年第 19 期，pp. 30–34；另有二手来源称刊于《中国检察官》2023 年第 19 期——**刊名存在冲突，见第 8 节**）
> 摘要逐字："通过对**两万三千余份**帮信罪判决书的实证研究，发现本罪在实践中存在……**支付结算金额普遍远超现行司法解释规定标准**等适用困境。"

> **《帮助信息网络犯罪活动罪的司法适用特征实证研究》**（国家哲学社会科学文献中心，河北省法学会 2023 年度课题 HBF23B033）
> 摘要逐字："通过对中国裁判文书网中的 **19436 例**帮助信息网络犯罪活动罪裁判文书进行信息抽取、统计分析、数据建模等实证研究"
> ⚠️ 刊名与年份未核到，见第 8 节。

> **《帮助信息网络犯罪活动罪的司法困境纾解及诉源治理——以 G 省 N 市法院 300 份裁判文书为分析样本》**（宾阳县人民法院网站）
> 逐字："提供银行卡用于支付结算，占比达 **95.62%**"；"犯罪分子善于利用微信、支付宝等平台转移资金、逃避法律监管，还采用**夜间诈骗**等方式拖延账户冻结时间"
> ⚠️ 法院实务文章。

**(c) 跑分平台运行机制（含资金流转结构描述）**

> **《非法第四方支付的刑法规制》**（中国法学网 iolaw.org.cn，2021-03）
> 逐字："跑分平台及其会员成为赌博网站及其赌客之间资金流转的'**中转**'账户和'**过渡**'账户"；"能有效利用分散且日常的支付账户进行收款，'**化整为零**'地将非法资金隐藏在用户的正常流水当中，再'**化零为整**'地归集为赌博网站中的庞大赌资"
> ⚠️ 法学论文，描述的是**机制**而非可计算的指标。

**(d) 唯一找到的基于中国真实交易数据的量化研究**

> **《基于贝叶斯分类的可疑金融交易识别研究》**（上海财经大学学报，qks.sufe.edu.cn PDF）
> 逐字："本实验所采用的源数据是选取某省企业 **2003—2007 年外汇账户交易数据，共计 11939 条记录，1274 个账户，其中包括业已确认的犯罪线索记录 210 条**"
> 字段：交易序号、企业代码、交易发生日、交易编码、资金收付标志、交易对象、交易对象所属国家或地区、交易金额（折美元）、洗钱标识
> ⚠️ **作者与年份未核到**（PDF 片段无署名）；数据陈旧（2003–2007）、非帮信罪/跑分场景。

### 4.2 义乌市检察院「两卡」犯罪 AFTER 数字监督模型（最贴近本项目需求的既有实务方案）

**复核时补入。** 这是本次调研中找到的、与本项目目标最接近的既有实务方案——检察机关已经把它做出来了。

> **《构建数字监督模型，精准打击"两卡"犯罪》**，最高人民检察院网站「理论研究」栏目，2023-01-31
> https://www.spp.gov.cn/llyj/202301/t20230131_599489.shtml
> ⚠️ 检察实务文章，非同行评议。作者署名未核（见第 8 节）。

**五步筛查（要点逐字）：**

| 步 | 名称 | 做什么 |
|---|---|---|
| **A** | 金额 Amount | 将被害人被骗钱款转入**当天**的流入流出数额与**近一周**的流入流出数额对比，确定是否有明显的交易额变动，并剔除无异常数据 |
| **F** | 频率 Frequency | 根据被骗资金流入涉案账户后短时间就流出的特点，**设定交易资金进出间隔时间的筛选项，将存在相同金额的快进快出现象的账户予以标注** |
| **T** | 门槛 Threshold | 结合帮信罪法律条文与司法解释，将「**流水 30 万元 + 查明 3000 元**」构罪标准融入模型，分层评估：被骗资金 3000 元以上、涉案日流水 30 万元以上的设为**一级可疑账户**，其余为二级 |
| **E** | 列举 Enumerate | 针对组织者，列举涉案一级账户的**开卡地、取现地、户主信息、其他对手账户信息（如支付宝、微信）**，通过海量数据碰撞，**发现重合点较多的地点、资金流入账户，从而达到追索组织者的目的** |
| **R** | 报告 Report | 将可疑银行卡户主身份信息移送公安机关，与办案信息库对比；未在库人员经分批核验后，监督公安机关立案 |

**实战效果（逐字）**：2021 年 5 月，被害人葛某向义乌市公安机关报案称被诈骗 500 余万元。公安机关初查发现涉案资金流向 **80 余个账户**，经进一步筛查，对其中 **12 个账户户主立案侦查**。2022 年 1 月，义乌市检察院以此案为切入点搭建该模型。

**对本项目的四点含义：**

1. **E 步就是「共同对手方」的实务版**——「数据碰撞发现重合点较多的资金流入账户，从而追索组织者」。这不是本项目的发明，是检察机关已在用的方法，而且文章明确写出目标是**追索组织者**，与本项目「推测同伙」的原始动机直接对应。
2. **F 步给出了快进快出的实务判定口径**：不是固定时间窗，而是「设定进出间隔时间筛选项 + **相同金额**」。后者（金额匹配）与 3.1(b) 的 pass-through 模板思路一致。
3. **T 步把法律门槛写进了模型**（流水 30 万 + 查明 3000 元）。⚠️ 这是文章自述，本次未核到司法解释原文，**不得作为系统阈值直接使用**（见 6.3 与第 8 节）。
4. **80 → 12 的收敛比**是本项目价值主张的现成参照：工具的作用就是把 80 个账户收敛到 12 个值得立案的。

### 4.3 明确报告的空白

- **未找到**任何一篇中国学者基于中国案件数据、给出可复现资金流转特征（时间窗、金额分布、拓扑指标）的同行评议实证研究。
- **未找到**把「跑分平台资金链路」与图算法（社区发现、子图匹配）结合的中国学术论文。
- **未找到**「帮信罪涉案账户」的公开数据集。
- 中文法学文献中反复出现的量化门槛（如「支付结算金额 100 万元」「违法所得 5 万元」「20 万 / 30 万」），在检索到的来源之间**互相矛盾**，且本次未核到司法解释原文，**不得写入系统**（见第 8 节）。

---

## 5. 公开基准数据集

| 名称 | 规模 | 标签 | 局限 |
|---|---|---|---|
| **IBM AMLworld**（HI/LI × Small/Medium/Large，Kaggle）<br>出处：Altman et al. 2023，Table 4 | HI-Small：515K 账户 / 5M 交易 / 3.6K 洗钱交易（1/981）<br>LI-Small：705K / 7M / 4.0K（1/1942）<br>HI-Medium：2077K / 32M / 35K（1/905）<br>LI-Medium：2028K / 31M / 16K（1/1948）<br>HI-Large：2116K / 180M / 223K（1/807）<br>LI-Large：2064K / 176M / 100K（1/1750） | 交易级二分类（是否洗钱）+ `*_Patterns.txt` 标注所属形态（8 种之一） | **合成数据**，标签完备但形态由生成器植入，不反映真实洗钱分布；作者自述 "not all laundering in the data follows one of these 8 patterns"；洗钱比例极低（1/800–1/1950）；多银行模拟，单行视角需过滤 |
| **AMLSim**（IBM GitHub）<br>出处：Weber et al. 2018（NIPS Workshop, arXiv:1812.00076）；Suzumura & Kanezashi 2021（`@misc`） | 论文实验用 **1M 节点 / 9M 边**；参数化生成，1K/10K/100K 等多档 | 账户级 SAR 标记 + 交易级 alert 标记 + `alertPatterns.csv` 形态标签 | **无正式数据集发布**，需自行跑模拟器（Java + MASON）；**八种形态无同行评议原始论文**；正常交易由 PaySim 派生 |
| **PaySim**（Kaggle `ealaxi/paysim1`）<br>出处：Lopez-Rojas, E. A., Elmir, A., & Axelsson, S. (2016). PaySim: A financial mobile money simulator for fraud detection. *EMSS 2016*；另见 Lopez-Rojas, Axelsson & Baca (2018), *Int. J. Simulation and Process Modelling* 13(4):377–386, DOI 10.1504/IJSPM.2018.093756 | Kaggle 主文件约 **6,362,620 笔交易 / 744 个小时步（约 30 天）/ 8,213 笔欺诈（约 0.129%）**<br>⚠️ 规模数字来自二手来源（GitHub 数据说明文档），原论文只描述模拟器 | 交易级 `isFraud` 二分类 | **只模拟一种欺诈类型**，欺诈者逻辑过于简单（已被多篇后续工作批评）；非银行账户转账场景，是**移动钱包**（非洲某国 M-Pesa 类服务）；原论文明确说"注入恶意欺诈行为不在本文范围" |
| **Elliptic**（Kaggle `ellipticco/elliptic-data-set`）<br>出处：Weber, M., Domeniconi, G., Chen, J., Weidele, D. K. I., Bellei, C., Robinson, T., & Leiserson, C. E. (2019). Anti-Money Laundering in Bitcoin: Experimenting with Graph Convolutional Networks for Financial Forensics. *KDD '19 Workshop on Anomaly Detection in Finance*. arXiv:1908.02591 | **203,769 个交易节点 / 234,355 条边 / 49 个时间步（每步约两周）/ 166 个特征**（前 94 局部 + 后 72 邻域聚合） | 节点级三分类：**1=illicit 4,545（2.2%）/ 2=licit 42,019（20.6%）/ 3=unknown 157,205（77.2%）** | **比特币**，非银行流水；节点是交易不是账户；**77% 无标签**；标签基于 Elliptic 公司的取证启发式，非完美真值；特征因知识产权未公开语义；许可 CC BY-NC-ND 4.0（不可演绎/商用） |
| **Elliptic++**（GitHub `git-disl/EllipticPlusPlus`）<br>出处：Elmougy, Y., & Liu, L. (2023). Demystifying Fraudulent Transactions and Illicit Nodes in the Bitcoin Network for Financial Forensics. *KDD '23*. DOI 10.1145/3580305.3599803 / arXiv:2306.06108 | 交易子集同 Elliptic；**地址子集：822,942 个钱包地址 / 每个 56 个特征 / 1.27M 时间交互**；四种图表示（交易-交易、地址-地址、地址-交易、用户实体） | 同 Elliptic（1/2/3） | 同 Elliptic 的比特币场景限制；地址级标签覆盖率更低；四种图视图不可直接等价比较（2026 年 arXiv:2604.23494 专门论证了这一点） |
| **SynthAML**<br>出处：Jensen, R. I. T., Ferwerda, J., Jørgensen, K. S., Jensen, E. R., Borg, M., Krogh, M. P., Jensen, J. B., & Iosifidis, A. (2023). A synthetic data set to benchmark anti-money laundering methods. *Scientific Data*, 10(1), 661. DOI 10.1038/s41597-023-02569-2 | **20,000 条 AML 预警 / 超过 1600 万笔交易**，两张表（预警表 + 交易表） | **预警级标签：Report / Dismiss**（是否报送监管） | 交易只有 4 个特征（时间戳、借贷方向、交易类型 card/cash/international/wire、金额 log-DKK 标准化），**没有对手方 ID，无法建图**；金额已标准化，**丢失绝对量纲**；用 SDV 生成，非结构化洗钱植入 |

**对本项目的可用性判断**：
- **最贴合**：IBM AMLworld（银行账户、有对手方、有金额、有时间、有形态标签）——可用于验证形态检测器的召回，但**不能用来标定阈值**，因为洗钱比例与形态分布是生成器设定的。
- **不可用**：SynthAML（无对手方，无法建图）；Elliptic / Elliptic++（比特币，节点粒度与银行流水不同）。
- **注意**：所有公开数据集都**没有中国监管语境下的金额量级**（人民币 5 万/20 万/50 万/200 万门槛），阈值标定必须另寻依据。

---

## 6. 对本项目的结论

### 6.1 可以写进系统、且有明确出处的规则

| 规则 | 判定条件（建议） | 引用 |
|---|---|---|
| **Fan-out** | 时间窗内出度（不同下游对手数）≥ k，k ≥ 2 | Altman et al. 2023, §3.2（定义原文）；Suzumura & Kanezashi 2021（溯源，标注为仓库） |
| **Fan-in** | 时间窗内入度（不同上游对手数）≥ k，k ≥ 2 | 同上 |
| **Gather-scatter** | 同一账户同时满足 fan-in 与 fan-out | Altman et al. 2023, §3.2 |
| **Scatter-gather** | 存在 v、u 与中间集合 M，`out(v) ∩ in(u) ⊇ M`，`\|M\| ≥ 2` | Altman et al. 2023, §3.2；Starnini et al. 2021（Problem 1，≥3 节点、<20 账户） |
| **Cycle（资金回流）** | 有向简单环，长度 3–10 | Altman et al. 2023（"simple cycles of length up to 10"，GFP 工程配置）；Blanuša et al. 2024（环枚举算法） |
| **Bipartite / Stack** | 二部图诱导子图 / 多层二部图（深度 ≥ 3） | Altman et al. 2023, §3.2 |
| **中间账户「过手」特征（zero-out）** | 中间账户进出金额差 / 流入金额 → 接近 0 | CubeFlow, Sun et al. 2021（"Zero out middle accounts" 定性定义）；FlowScope, Li et al. 2020（中间节点净流入流出） |
| **Pass-through 模板（进出金额匹配）** | 入边与出边配对，资产一致、时间在后、金额相似度 ≥ 99% | Climaco 2026, arXiv:2609.20737（预印本，⚠️ 以太坊场景） |
| **时序约束** | 源→中间 的交易早于 中间→汇；全部交易落在同一时间窗 | Starnini et al. 2021（Problem 1）；SMoTeF, Shadrooh & Nørvåg 2024（时序 + 最大时序流） |
| **「快进快出、账户不留余额」** | 余额/日交易额比值极小；进出在极短时间内完成 | 人民银行《可疑交易类型和识别点对照表》（**监管文件**："1 分钟左右完成交易"、"余额与日交易额呈固定比例 1‰-4‰"）；CubeFlow 2021（定性） |
| **大额/拆分监测** | 按客户单边累计，对照 5 万（现金）/ 20 万（跨境）/ 50 万（境内自然人）/ 200 万（非自然人） | 人民银行令〔2016〕第 3 号第五条（**监管文件，一手**） |
| **排序指标** | 少数类 F1 / Precision / Recall / PR 曲线；预算受限时用 yield@budget | Altman et al. 2023；Malik 2026（预印本） |

### 6.2 必须删除或彻底降级的规则

| 规则 | 处理 | 理由 |
|---|---|---|
| **敏感备注 / 关键词命中** | **删除** | 完全未找到文献依据。唯一的 SAS 白皮书（Cook & Herron 2018）不提供任何关键词或判定规则。若保留，只能作为「人工复核提示」，不得参与强度打分。 |
| **夜间交易** | **降级为弱特征，且时间窗需自行标定** | 证据互相矛盾：监管文件说「午夜或凌晨」「凌晨 1–3 点」，Lokanan 2022 说「清晨」。无同行评议的量化定义。 |
| **整数金额** | **降级为弱特征，不得单独成条** | 无同行评议判定条件；反向证据显示合规市场本身约 30% 交易为整数金额（Cong et al. 2021）；监管文件只提「吉利数」这类不可量化的说法。 |
| **「接近 1 万美元即拆分」** | **删除** | 这是美国 CTR 阈值（Welling 1989/1993），中国门槛是 5 万/20 万/50 万/200 万（人民银行令〔2016〕第3号）。且 Jensen et al. 2025 在真实银行数据上未发现任何 smurfing。 |
| **「度数高 = 可疑」** | **删除/反转** | Starnini et al. 2021 明确把高入度/高出度节点当作**正常账户**剔除（度 > 50 的节点只占 0.2% 却占近 50% 的边）。 |
| **Precision@K** | **不得声称为 AML 标准指标** | 未找到 AML 文献依据。用 yield@budget 或 PR 曲线替代。 |

### 6.3 需要进一步查证才能决定的

1. **时间窗 ΔT 与最小金额阈值的具体取值**：Starnini 2021 明确说 ΔT 与金额阈值是「a certain threshold」但未给数；Altman 2023 的 6 小时 / 1 天是工程默认值。**建议**：把这些参数做成**可配置项并在界面上标注「未经文献验证的工程默认值」**，不要在文档里写成「文献阈值」。
2. **「同伙」推断的合法性边界**：八种形态的原文前提是 "the laundering entity owns or controls all accounts used"（同一实控人），**不是「多个独立同伙」**。本项目若要输出「账户关系强度」，应表述为「同一控制人/同一资金链路的可能性」，不要表述为「同伙」。
3. **中国语境下的量化门槛**：中文法学文献里反复出现的「支付结算金额 100 万 / 违法所得 5 万 / 20 万 / 30 万」互相矛盾，且未核到司法解释原文。**在核到原文之前不得写入系统。**
4. **中文文献的可引用性**：第 4 节所有条目都是实务/法学文章，无一提供可复现的资金特征。**若毕业课题需要「中国案件实证」这一节，目前只能如实写作「未找到」。**

---

## 参考文献

### 洗钱形态与检测方法

1. Altman, E., Blanuša, J., von Niederhäusern, L., Egressy, B., Anghel, A., & Atasu, K. (2023). Realistic Synthetic Financial Transactions for Anti-Money Laundering Models. *37th Conference on Neural Information Processing Systems (NeurIPS 2023), Datasets and Benchmarks Track*, pp. 29851–29874. arXiv:2306.16424. DOI 10.52202/075280-1300.
2. Suzumura, T., & Kanezashi, H. (2021). *Anti-Money Laundering Datasets: InPlusLab Anti-Money Laundering Data*. https://github.com/IBM/AMLSim （`@misc`，软件仓库，非同行评议）
3. Weber, M., Chen, J., Suzumura, T., Pareja, A., Ma, T., Kanezashi, H., Kaler, T., Leiserson, C. E., & Schardl, T. B. (2018). Scalable Graph Learning for Anti-Money Laundering: A First Look. *NIPS 2018 Workshop on Challenges and Opportunities for AI in Financial Services*. arXiv:1812.00076.
4. Weber, M., Domeniconi, G., Chen, J., Weidele, D. K. I., Bellei, C., Robinson, T., & Leiserson, C. E. (2019). Anti-Money Laundering in Bitcoin: Experimenting with Graph Convolutional Networks for Financial Forensics. *KDD '19 Workshop on Anomaly Detection in Finance*. arXiv:1908.02591.
5. Elmougy, Y., & Liu, L. (2023). Demystifying Fraudulent Transactions and Illicit Nodes in the Bitcoin Network for Financial Forensics. *Proceedings of the 29th ACM SIGKDD Conference on Knowledge Discovery and Data Mining (KDD '23)*. DOI 10.1145/3580305.3599803. arXiv:2306.06108.
6. Starnini, M., Tsourakakis, C. E., Zamanipour, M., Panisson, A., Allasia, W., Fornasiero, M., Li Puma, L., Ricci, V., Ronchiadin, S., Ugrinoska, A., Varetto, M., & Moncalvo, D. (2021). Smurf-Based Anti-money Laundering in Time-Evolving Transaction Networks. *ECML PKDD 2021, Lecture Notes in Computer Science*, pp. 171–186. DOI 10.1007/978-3-030-86514-6_11.
7. Li, X., Liu, S., Li, Z., Han, X., Shi, C., Hooi, B., Huang, H., & Cheng, X. (2020). FlowScope: Spotting Money Laundering Based on Graphs. *Proceedings of the AAAI Conference on Artificial Intelligence*, 34(04), 4731–4738.
8. Lee, M.-C., Zhao, Y., Wang, A., Liang, P. J., Akoglu, L., Tseng, V. S., & Faloutsos, C. (2020). AutoAudit: Mining Accounting and Time-Evolving Graphs. *2020 IEEE International Conference on Big Data (Big Data)*, pp. 950–956. DOI 10.1109/BigData50022.2020.9378346. arXiv:2011.00447.
9. Shadrooh, S., & Nørvåg, K. (2024). SMoTeF: Smurf money laundering detection using temporal order and flow analysis. *Applied Intelligence*, 54, 7461–7478. DOI 10.1007/s10489-024-05545-4.
10. Sun, X., Zhang, J., Zhao, Q., Liu, S., Chen, J., Zhuang, R., Shen, H., & Cheng, X. (2021). CubeFlow: Money Laundering Detection with Coupled Tensors. arXiv:2103.12411. （作者主页 PDF 文件名标注 PAKDD 2021；会议信息未从一手页面核到）
11. Zhdanova, M., Repp, J., Rieke, R., Gaber, C., & Hemery, B. (2014). No Smurfs: Revealing Fraud Chains in Mobile Money Transfers. *2014 Ninth International Conference on Availability, Reliability and Security (ARES)*, pp. 11–20. DOI 10.1109/ARES.2014.10.
12. Prado-Romero, M. A., Doerr, C., & Gago-Alonso, A. (2018). Discovering Bitcoin Mixing Using Anomaly Detection. *Progress in Pattern Recognition, Image Analysis, Computer Vision, and Applications (CIARP 2017)*, LNCS 10657, pp. 534–541. DOI 10.1007/978-3-319-75193-1_64.
13. Blanuša, J., Cravero Baraja, M., Anghel, A., von Niederhäusern, L., Altman, E., Pozidis, H., & Atasu, K. (2024). Graph Feature Preprocessor: Real-time Subgraph-based Feature Extraction for Financial Crime Detection. *5th ACM International Conference on AI in Finance (ICAIF '24)*, pp. 222–230. DOI 10.1145/3677052.3698674. arXiv:2402.08593.
14. Chen, Z., Khoa, L. D. V., Teoh, E. N., Nazir, A., Karuppiah, E. K., & Lam, K. S. (2018). Machine learning techniques for anti-money laundering (AML) solutions in suspicious transaction detection: a review. *Knowledge and Information Systems*, 57(2), 245–285. DOI 10.1007/s10115-017-1144-z.
15. Gao, Z., & Ye, M. (2007). A framework for data mining-based anti-money laundering research. *Journal of Money Laundering Control*, 10(2), 170–179. DOI 10.1108/13685200710746875.
16. Koelbing, M., Kieseberg, K., Çulha, C., Garn, B., Simos, D. E., et al. (2024). Modelling smurfing patterns in cryptocurrencies with integer partitions. *IET Blockchain*. DOI 10.1049/blc2.12087.
17. Jensen, R. I. T., Ferwerda, J., & Wewer, C. R. (2025). Searching for Smurfs: Testing if Money Launderers Know Alert Thresholds. *Journal of Quantitative Criminology*, 42(2), 213–226. DOI 10.1007/s10940-025-09617-7. （Open Access）
18. Climaco, P. (2026). An Interpretable Approach to Money Laundering Detection in Transaction Graphs using Pass-Through Templates. arXiv:2609.20737. （**预印本，单作者，未同行评议**）

### 图指标与社区发现

19. Freeman, L. C. (1977). A set of measures of centrality based on betweenness. *Sociometry*, 40(1), 35–41. DOI 10.2307/3033543.
20. Brin, S., & Page, L. (1998). The anatomy of a large-scale hypertextual Web search engine. *Computer Networks and ISDN Systems*, 30(1–7), 107–117. DOI 10.1016/S0169-7552(98)00110-X.
21. Blondel, V. D., Guillaume, J.-L., Lambiotte, R., & Lefebvre, E. (2008). Fast unfolding of communities in large networks. *Journal of Statistical Mechanics: Theory and Experiment*, 2008(10), P10008. DOI 10.1088/1742-5468/2008/10/P10008. arXiv:0803.0476.

### 数据集

22. Lopez-Rojas, E. A., Elmir, A., & Axelsson, S. (2016). PaySim: A financial mobile money simulator for fraud detection. *Proceedings of the 28th European Modeling and Simulation Symposium (EMSS 2016)*.
23. Lopez-Rojas, E. A., Axelsson, S., & Baca, D. (2018). Analysis of fraud controls using the PaySim financial simulator. *International Journal of Simulation and Process Modelling*, 13(4), 377–386. DOI 10.1504/IJSPM.2018.093756.
24. Jensen, R. I. T., Ferwerda, J., Jørgensen, K. S., Jensen, E. R., Borg, M., Krogh, M. P., Jensen, J. B., & Iosifidis, A. (2023). A synthetic data set to benchmark anti-money laundering methods. *Scientific Data*, 10(1), 661. DOI 10.1038/s41597-023-02569-2.

### 法律与监管（一手来源，非学术论文）

25. Welling, S. N. (1989). Smurfs, Money Laundering, and the Federal Criminal Law: The Crime of Structuring Transactions. *University of Florida Law Review*, 41, 287.
26. Welling, S. N. (1993). Money Laundering: The Anti-Structuring Laws. *Alabama Law Review*, 44(3), 787–799. https://uknowledge.uky.edu/law_facpub/28
27. 中国人民银行令〔2016〕第 3 号《金融机构大额交易和可疑交易报告管理办法》，2016-12-28 发布，2017-07-01 施行。https://www.pbc.gov.cn/fanxiqianju/135153/135173/3286153/index.html
28. 中国人民银行反洗钱局《可疑交易类型和识别点对照表（银行业参考版）》（附件 2）。https://www.pbc.gov.cn/tiaofasi/144941/3581332/3587261/2018080814444652519.pdf

### 中文实证与实务（非同行评议或刊名待核）

29. 《支付结算型信息网络犯罪帮助行为的实证分析——以 J 省 F 市人民检察院办案实践为例》。新余市人民检察院 / 安福县人民检察院网站 PDF。https://www.xinyu.jcy.gov.cn/swyj/202306/P020230606354637071812.pdf （作者与刊物未署名）
30. 刘树德、江珞伊：《帮信罪之"犯罪"认定的司法困境与出路》。https://xbbjb.ucass.edu.cn/__local/6/BC/DC/7E013835CDC04A56DD84D752421_22B64B0B_61987E.pdf
31. 佟泽鸿、夏伟、杜宣：《罪刑法定原则视角下帮信罪的实证分析与限缩适用》。《检察实践》2023 年第 19 期，pp. 30–34（刊名存疑，见第 8 节）。
32. 《帮助信息网络犯罪活动罪的司法困境纾解及诉源治理——以 G 省 N 市法院 300 份裁判文书为分析样本》。宾阳县人民法院。https://byxfy.gxcourt.gov.cn/article/detail/2024/10/id/8153946.shtml
33. 《非法第四方支付的刑法规制》。中国法学网，2021-03。http://www.iolaw.org.cn/zxzp/xzwjzp/202103/t20210317_5319224.shtml
34. 《"两卡"型帮助信息网络犯罪活动罪法律适用问题探析》。法治网，2021-12-20。https://www.legaldaily.com.cn/zt/content/2021-12/20/content_8646498.htm
35. 《基于贝叶斯分类的可疑金融交易识别研究》。上海财经大学学报。https://qks.sufe.edu.cn/j/PDFFull/A160824001601.pdf （作者与年份未核到）

### 其他（明确标注为非同行评议）

36. Frank, R., & Gonzales Burnside, A. R. (2025). Detecting Money Laundering: Exploratory Anomaly Detection of Money Laundering Typologies from FINTRAC Disclosures. *CrimRxiv*. DOI 10.21428/cb6ab371.54bdd279. （**预印本，未同行评议**）
37. Cong, L. W., Li, X., Tang, K., & Yang, Y. (2021). Crypto Wash Trading. arXiv:2108.10984. （工作论文；期刊发表信息未核）
38. Malik, A. (2026). Do Transaction-Level and Actor-Level AML Queues Agree? An Empirical Evaluation of Granularity Effects on the Elliptic++ Graph. arXiv:2604.23494. （**预印本，单作者，未同行评议**）
39. The round-dollar signature: round-number clustering in stablecoin transfer amounts. *Applied Economics Letters*. DOI 10.1080/13504851.2026.2770819. （作者未核到）
40. Cook, A., & Herron, B. (2018). Harvesting Unstructured Data to Reduce Anti-Money Laundering (AML) Compliance Risk. *SAS Global Forum 2018*, Paper SAS2225-2018. （**厂商白皮书，非研究论文**）
41. Lokanan, M. (2022). Predicting Money Laundering Using Machine Learning and Artificial Neural Networks Algorithms in Banks. *Journal of Applied Security Research*. DOI 10.1080/19361610.2022.2114744.
42. GARG-AML against Smurfing: A Scalable and Interpretable Graph-Based Framework for Anti-Money Laundering. arXiv:2506.04292. （作者未核到；**预印本**）
43. An AI Security Agent for Banking: Multi-Vector Fraud and AML Detection Across Retail and Corporate Accounts. arXiv:2606.17555. （作者未核到；**预印本**，其 pass-through ratio 阈值无出处，不建议引用）
44. LAS-GNN: A Graph Neural Network for Temporal Money Laundering Motif Detection. DOI 10.1145/3768292.3770410. （作者未核到）

### 复核时补入（2026-12-15）

45. 中国人民银行《关于加强支付结算管理 防范电信网络新型违法犯罪有关事项的通知》附件 1「可疑交易特征」（发布于 2016 年）。https://www.pbc.gov.cn/goutongjiaoliu/113456/113469/2025092212544083008/index.html （**监管文件，一手来源**；文号未核，见第 8 节）
46. 《构建数字监督模型，精准打击"两卡"犯罪》。最高人民检察院网站「理论研究」栏目，2023-01-31。https://www.spp.gov.cn/llyj/202301/t20230131_599489.shtml （**检察实务文章，非同行评议**；作者署名未核，见第 8 节）

---

## 待核实

以下条目在检索中出现过，但**无法从一手来源确证**，因此**未用于任何结论**。

| 条目 | 为什么无法确认 |
|---|---|
| **Rosvall, M., & Bergstrom, C. T. (2008). Maps of random walks on complex networks reveal community structure. *PNAS*, 105(4), 1118–1123.** | 只在一篇中文文章（澎湃新闻）的参考文献列表中看到完整条目；PNAS 官网页面未核到。卷期页码可信度中等，但**未从一手来源确认**。若要引用 Infomap，需先核 PNAS 页面。 |
| **Egressy, B., von Niederhäusern, L., Blanuša, J., Altman, E., & Atasu, K. (2023). Provably Powerful Graph Neural Networks for Directed Multigraphs. AAAI 2024.** | 在 alphaxiv 作者页上看到标题与 2023-06-20 日期，另在 LAS-GNN 论文引言中看到 "Egressy et al. (AAAI 2024)" 的引用；**arXiv ID、AAAI 论文集页码、DOI 均未核到**。本文正文因此未引用其内容。 |
| **八种洗钱形态的首创论文** | Altman et al. 2023 与 LAS-GNN 都把这八种形态归给 "Suzumura and Kanezashi"，但 AMLSim 只有 GitHub 仓库与 `@misc`。**没有找到任何同行评议论文首次定义这八种形态。** 这是一个真实的引用断层，不是检索不充分。 |
| **帮信罪司法解释的量化门槛** | 检索到的二手来源互相矛盾：一处称「支付结算金额达到 100 万元或违法所得 5 万元以上」，另一处称「20 万、30 万及 100 元的入罪门槛」。**未核到 2019 年《办理非法利用信息网络、帮助信息网络犯罪活动等刑事案件适用法律若干问题的解释》原文**，因此第 4 节与第 6 节均未写入任何具体门槛。 |
| **佟泽鸿、夏伟、杜宣一文的刊名** | 法信数据库（faxin.cn）记为《检察实践》2023 年第 19 期；另一二手来源（今日头条读书笔记）称《中国检察官》2023 年第 19 期。**两者冲突，未核到期刊官网**。 |
| **《帮助信息网络犯罪活动罪的司法适用特征实证研究》的刊名与年份** | 国家哲学社会科学文献中心有条目（河北省法学会 2023 年度课题 HBF23B033，19436 份裁判文书），但**刊名与发表年份未核到**（条目 ID `HNJCXYXB12025005003` 暗示 2025 年某学报）。 |
| **《基于贝叶斯分类的可疑金融交易识别研究》的作者与年份** | 上海财经大学学报网站可下载 PDF，实验数据描述完整（11939 条记录、1274 账户、210 条犯罪线索、2003–2007 年），但**检索片段中无作者署名与发表年份**。 |
| **《支付结算型信息网络犯罪帮助行为的实证分析》的作者** | PDF 无署名；仅确证其存在于两个 .gov.cn 域名下。 |
| **Ren, Wang, Zhang & Zhang (2023)，"Cash in the Darkness"** | VoxChina 上有作者自撰的摘要（222 个中国城市、2016–2019 年、1.65 亿张银行卡、「夜间 00:00–05:59 取现比例与犯罪活动正相关，1 个标准差的案件数增长对应夜间取现比例 16.8% 标准差的上升」），但**原论文的期刊 / DOI / 发表状态均未核到**。这是「夜间交易」方向唯一的大样本中国证据，因无法确证而未用于结论。 |
| **Precision@K 在 AML 中的出处** | 检索未找到。可能是检索词或范围问题，但按当前证据**应如实记为未找到**。 |
| **Starnini et al. 2021 的 ΔT 与最小金额阈值具体取值** | 论文正文只写 "a certain threshold" 与 "a time window of ΔT days"，**未给数值**。这是原文缺失，不是检索失败。 |
| **arXiv:2606.17555 的 pass-through ratio 区间 [0.85, 1.05] / [0.30, 2.00]** | 预印本自述，**无出处、无验证**。已明确标注为不可引用。 |
| **央行《关于加强支付结算管理 防范电信网络新型违法犯罪有关事项的通知》的文号** | 标题、正文、附件 1 特征清单均已从 pbc.gov.cn 页面逐字核对，但**文号（如「银发〔2016〕第 X 号」）未从该页面确认**。引用时写标题 + URL，暂不写文号。 |
| **《构建数字监督模型，精准打击"两卡"犯罪》的作者署名** | 最高检网站页面已确认存在且内容完整，但**检索片段中无作者署名**。引用时写标题 + 栏目 + 日期。 |
| **AFTER 模型中「流水 30 万元 + 查明 3000 元」的门槛** | 该数字出自义乌市检察院文章自述，**未核到司法解释原文**。与第 4 节其他中文来源的门槛互相矛盾（同上「帮信罪司法解释的量化门槛」条目）。**不得写入系统。** |
| **Jensen, Ferwerda & Wewer 的年份** | 已确认存在。Google Scholar 记在线发表 2025-07-05，EconPapers 记为 *Journal of Quantitative Criminology* 2026 年第 42 卷第 2 期。**引用时建议写「2025 年在线发表，2026 年刊出」**，避免年份歧义。 |
