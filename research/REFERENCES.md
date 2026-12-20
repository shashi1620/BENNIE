# Research References & Bibliography

Third-party research paper PDF binaries have been omitted from this public repository to respect publisher copyrights and redistribution terms. Official publication details, DOIs, and authoritative links for all 22 reference papers analyzed during BENNIE's design are documented below.

Summary analyses and architectural mappings remain available in:
- [`research/RESEARCH_ANALYSIS.md`](RESEARCH_ANALYSIS.md)
- [`research/RESEARCH_TO_IMPLEMENTATION_MAP.md`](RESEARCH_TO_IMPLEMENTATION_MAP.md)
- [`docs/research/research_inventory.md`](../docs/research/research_inventory.md)
- [`docs/research/research-analysis/research_to_implementation_matrix.md`](../docs/research/research-analysis/research_to_implementation_matrix.md)

---

## Reference Papers (22)

### 1. A Survey of WebAgents: Towards Next-Generation AI Agents for Web Automation with Large Foundation Models
- **Authors:** Liangbo Ning, Ziran Liang, Zhuohang Jiang, Haohao Qu, Yujuan Ding, Wenqi Fan, Xiao-yong Wei, Shanru Lin, Hui Liu, Philip S. Yu, Qing Li
- **Publication Year:** 2025
- **Conference / Journal:** *Proceedings of the 31st ACM SIGKDD Conference on Knowledge Discovery and Data Mining V.2 (KDD '25)*
- **DOI:** `10.1145/3711896.3736555`
- **Official Publication URL:** https://doi.org/10.1145/3711896.3736555 (Extended version: https://arxiv.org/abs/2503.23350)
- **Relevance to BENNIE:** Informed BENNIE's three-stage perception–planning–execution architecture across `Oculus`, `Cortex`, and `Striker` (`backend/perception/`, `backend/planning/`, `backend/execution/`).

### 2. A Real-World WebAgent with Planning, Long Context Understanding, and Program Synthesis
- **Authors:** Izzeddin Gur, Hiroki Furuta, Austin Huang, Mustafa Safdari, Yutaka Matsuo, Douglas Eck, Aleksandra Faust
- **Publication Year:** 2024
- **Conference / Journal:** *Twelfth International Conference on Learning Representations (ICLR 2024)*
- **DOI:** Not listed in source copy
- **Official Publication URL:** https://arxiv.org/abs/2307.12856
- **Relevance to BENNIE:** Guided task decomposition in `Cortex` (`backend/planning/`) and interactive HTML pruning/summarization in `DOMExtractor` (`backend/perception/`).

### 3. WebArena: A Realistic Web Environment for Building Autonomous Agents
- **Authors:** Shuyan Zhou, Frank F. Xu, Hao Zhu, Xuhui Zhou, Robert Lo, Abishek Sridhar, Xianyi Cheng, Tianyue Ou, Yonatan Bisk, Daniel Fried, Uri Alon, Graham Neubig
- **Publication Year:** 2024
- **Conference / Journal:** *Twelfth International Conference on Learning Representations (ICLR 2024)*
- **DOI:** Not listed in source copy
- **Official Publication URL:** https://webarena.dev/
- **Relevance to BENNIE:** Motivated evaluating browser agents on realistic multi-site workflows and functional correctness rather than static mockups (`backend/execution/`, `backend/verification/`).

### 4. WebArena Verified
- **Authors:** Amine El Hattami, Megh Thakkar, Nicolas Chapados, Christopher Pal
- **Publication Year:** 2025
- **Conference / Journal:** *39th Conference on Neural Information Processing Systems (NeurIPS 2025) Workshop: Scaling Environments for Agents*
- **DOI:** Not listed in source copy
- **Official Publication URL:** https://github.com/ServiceNow/webarena-verified (Project portal: https://webarena.dev/)
- **Relevance to BENNIE:** Directly shaped `Verdict` (`backend/verification/`) using structured status codes (`COMPLETED`, `PARTIALLY_COMPLETED`, `FAILED`), type-aware comparators, and evidence-backed state checks to prevent false positives.

### 5. Test automation with selenium: A survey
- **Authors:** Boni García, Filippo Ricca, Maurizio Leotta, Mario Munoz-Organero
- **Publication Year:** 2026
- **Conference / Journal:** *Information and Software Technology*, Vol. 194, Article 108077 (Elsevier)
- **DOI:** `10.1016/j.infsof.2026.108077`
- **Official Publication URL:** https://doi.org/10.1016/j.infsof.2026.108077
- **Relevance to BENNIE:** Informed locator resilience, DOM-mutation handling, and state-aware synchronization in BENNIE's Playwright browser primitives (`backend/execution/primitives.py`).

### 6. SeeClick: Harnessing GUI Grounding for Advanced Visual GUI Agents
- **Authors:** Kanzhi Cheng, Qiushi Sun, Yougang Chu, Fangzhi Xu, Yantao Li, Jianbing Zhang, Zhiyong Wu
- **Publication Year:** 2024
- **Conference / Journal:** *Proceedings of the 62nd Annual Meeting of the Association for Computational Linguistics (ACL 2024, Volume 1: Long Papers)*, pp. 9313–9332
- **DOI:** `10.18653/v1/2024.acl-long.505`
- **Official Publication URL:** https://doi.org/10.18653/v1/2024.acl-long.505 (Code: https://github.com/njucckevin/SeeClick)
- **Relevance to BENNIE:** Inspired BENNIE's on-demand screenshot-to-coordinate visual grounding via `qwen2.5vl:3b` for unlabeled or icon-only UI controls (`backend/perception/`, `backend/grounding/`).

### 7. Navigating the Digital World as Humans Do: Universal Visual Grounding for GUI Agents (UGround)
- **Authors:** Boyu Gou, Ruohan Wang, Boyuan Zheng, Yanan Xie, Cheng Chang, Yiheng Shu, Huan Sun, Yu Su
- **Publication Year:** 2025
- **Conference / Journal:** *Thirteenth International Conference on Learning Representations (ICLR 2025)*
- **DOI:** Not listed in source copy
- **Official Publication URL:** https://osu-nlp-group.github.io/UGround/
- **Relevance to BENNIE:** Informed viewport coordinate normalization and hybrid DOM + visual bounding-box cross-checking in `Crosshair` (`backend/grounding/`).

### 8. Intent detection for task-oriented conversational agents: A comparative study of recurrent neural networks and transformer models
- **Authors:** Mourad Jbene, Abdellah Chehri, Rachid Saadane, Smail Tigani, Gwanggil Jeon
- **Publication Year:** 2024
- **Conference / Journal:** *Expert Systems* (Wiley)
- **DOI:** `10.1111/exsy.13712`
- **Official Publication URL:** https://doi.org/10.1111/exsy.13712
- **Relevance to BENNIE:** Informed constraint extraction, ambiguity handling, and domain-specific intent routing in `Cortex` (`backend/planning/`).

### 9. A Survey on the Memory Mechanism of Large Language Model-based Agents
- **Authors:** Zeyu Zhang, Quanyu Dai, Xiaohe Bo, Chen Ma, Rui Li, Xu Chen, Jieming Zhu, Zhenhua Dong, Ji-Rong Wen
- **Publication Year:** 2025
- **Conference / Journal:** *ACM Transactions on Information Systems*, Vol. 43, No. 6, Article 155
- **DOI:** `10.1145/3748302`
- **Official Publication URL:** https://doi.org/10.1145/3748302
- **Relevance to BENNIE:** Guided the memory taxonomy, semantic/working-memory separation, retrieval scoring, and secret redaction in `Recall` (`backend/memory/`).

### 10. A survey on LLM-based multi-agent systems: workflow, infrastructure, and challenges
- **Authors:** Xinyi Li, Sai Wang, Siqi Zeng, Yu Wu, Yi Yang
- **Publication Year:** 2024
- **Conference / Journal:** *Vicinagearth*, Vol. 1, Article 9 (Springer)
- **DOI:** `10.1007/s44336-024-00009-2`
- **Official Publication URL:** https://doi.org/10.1007/s44336-024-00009-2
- **Relevance to BENNIE:** Informed bounded role specialization and central typed orchestration across BENNIE's nine modules (`backend/orchestration/`).

### 11. Metacognitive Self-Correction for Multi-Agent System via Prototype-Guided Next-Execution Reconstruction (MASC)
- **Authors:** Xu Shen, Qi Zhang, Song Wang, Zhen Tan, Xinyu Zhao, Laura Yao, Vaishnav Tadiparthi, Hossein Nourkhiz Mahjoub, Ehsan Moradi Pari, Kwonjoon Lee, Tianlong Chen
- **Publication Year:** 2026
- **Conference / Journal:** *Findings of the Association for Computational Linguistics (ACL Findings 2026)*
- **DOI:** `10.18653/v1/2026.findings-acl.1168`
- **Official Publication URL:** https://doi.org/10.18653/v1/2026.findings-acl.1168
- **Relevance to BENNIE:** Informed `Phoenix` step-level anomaly detection, causal post-action verification, and bounded replanning (`backend/orchestration/`, `backend/verification/`).

### 12. "Here, Let Me Help": An Empirical Study of User Interventions in Human–Web Agent Collaboration
- **Authors:** Joohee Kim, Jaehyeong Jeon, Sungbeom Cho, Minjeong Shin, Duc M. Nguyen, Sungahn Ko
- **Publication Year:** 2026
- **Conference / Journal:** *Proceedings of the ACM CHI Conference on Human Factors in Computing Systems (CHI 2026)*
- **DOI:** `10.1145/3772318.3791536`
- **Official Publication URL:** https://doi.org/10.1145/3772318.3791536
- **Relevance to BENNIE:** Directly shaped `Aegis` human-in-the-loop approval gates, pause/resume states, and manual browser takeover workflows (`backend/safety/`, `backend/execution/`, `frontend/`).

### 13. WASP: Benchmarking Web Agent Security Against Prompt Injection Attacks
- **Authors:** Ivan Evtimov, Arman Zharmagambetov, Chuan Guo, Aaron Grattafiori, Kamalika Chaudhuri
- **Publication Year:** 2025
- **Conference / Journal:** *39th Conference on Neural Information Processing Systems (NeurIPS 2025), Track on Datasets and Benchmarks*
- **DOI:** Not listed in source copy
- **Official Publication URL:** https://github.com/facebookresearch/wasp
- **Relevance to BENNIE:** Informed prompt-injection detection, instruction hierarchy (`User > System > Untrusted Web Content`), and data-exfiltration defenses in `Aegis` (`backend/safety/`).

### 14. Model Internals-based Answer Attribution for Trustworthy Retrieval-Augmented Generation (MIRAGE)
- **Authors:** Jirui Qi, Gabriele Sarti, Raquel Fernández, Arianna Bisazza
- **Publication Year:** 2024
- **Conference / Journal:** *Proceedings of the 2024 Conference on Empirical Methods in Natural Language Processing (EMNLP 2024)*, pp. 6037–6053
- **DOI:** `10.18653/v1/2024.emnlp-main.347`
- **Official Publication URL:** https://doi.org/10.18653/v1/2024.emnlp-main.347 (Code: https://github.com/Betswish/MIRAGE)
- **Relevance to BENNIE:** Guided claim-to-source provenance tracking and grounded citation checks in BENNIE's research pipeline (`backend/research/`).

### 15. SLOT: Structuring the Output of Large Language Models
- **Authors:** Darren Yow-Bang Wang, Zhengyuan Shen, Soumya Smruti Mishra, Zhichao Xu, Yifei Teng, Haibo Ding
- **Publication Year:** 2025
- **Conference / Journal:** *Proceedings of the 2025 Conference on Empirical Methods in Natural Language Processing: Industry Track (EMNLP 2025)*, pp. 472–491
- **DOI:** Not listed in source PDF
- **Official Publication URL:** https://aclanthology.org/2025.emnlp-industry.35/ (Preprint: https://arxiv.org/abs/2505.04016)
- **Relevance to BENNIE:** Informed strict Pydantic action schema validation, repair parsing, and bounded retries (`backend/schemas/`, `backend/models/`).

### 16. XGrammar: Flexible and Efficient Structured Generation Engine for Large Language Models
- **Authors:** Yixin Dong, Charlie F. Ruan, Yaxing Cai, Ruihang Lai, Ziyi Xu, Yilong Zhao, Tianqi Chen
- **Publication Year:** 2025
- **Conference / Journal:** *Proceedings of Machine Learning and Systems (MLSys 2025)*
- **DOI:** Not listed in source PDF
- **Official Publication URL:** https://arxiv.org/abs/2411.15100
- **Relevance to BENNIE:** Informed grammar- and JSON-schema-constrained decoding abstractions for compact local 3B models (`backend/models/`).

### 17. Beyond Efficiency: A Systematic Survey of Resource-Efficient Large Language Models
- **Authors:** Guangji Bai, Zheng Chai, Chen Ling, Shiyu Wang, Jiaying Lu, Nan Zhang, Tingwei Shi, Ziyang Yu, Mengdan Zhu, Yifei Zhang, Xinyuan Song, Carl Yang, Yue Cheng, Liang Zhao
- **Publication Year:** 2026
- **Conference / Journal:** *ACM Computing Surveys*, Vol. 58, No. 16, Article 422
- **DOI:** `10.1145/3845797`
- **Official Publication URL:** https://doi.org/10.1145/3845797
- **Relevance to BENNIE:** Informed quantization-aware local inference (`qwen2.5:3b` Q4_K_M), selective vision fallback, and 8 GB unified-memory budgeting (`backend/core/`, `backend/models/`).

### 18. LLM-Based Agents on the Edge: A Survey of Privacy, Scalability, Heterogeneity, and Autonomy
- **Authors:** Nikita Agrawal, Ruben Mayer
- **Publication Year:** 2026
- **Conference / Journal:** *Proceedings of the Thirty-Fifth International Joint Conference on Artificial Intelligence (IJCAI-26), Survey Track*, pp. 7722–7730
- **DOI:** `10.24963/ijcai.2026/858`
- **Official Publication URL:** https://doi.org/10.24963/ijcai.2026/858
- **Relevance to BENNIE:** Guided BENNIE's local-first architecture, private SQLite state, and selective opt-in external search providers (`backend/core/`, `backend/database/`).

### 19. A Large Language Models Based Autonomous Browser Agent
- **Authors:** Byagari Ashritha, Macha Mahalaxmi, Gugulothu Anjali
- **Publication Year:** 2026
- **Conference / Journal:** *International Journal of Scientific Research in Engineering and Management (IJSREM)*, Vol. 10, Issue 09
- **DOI:** `10.55041/IJSREM67179`
- **Official Publication URL:** https://doi.org/10.55041/IJSREM67179
- **Relevance to BENNIE:** Informed practical Playwright + LLM execution loops, indexed DOM extraction, and action verification (`backend/execution/`, `backend/orchestration/`).

### 20. Mind2Web 2: Evaluating Agentic Search with Agent-as-a-Judge
- **Authors:** Boyu Gou, Zanming Huang, Yuting Ning, Yu Gu, Michael Lin, Weijian Qi, Andrei Kopanev, Botao Yu, Bernal Jiménez Gutiérrez, Yiheng Shu, Chan Hee Song, Jiaman Wu, Shijie Chen, Hanane Nour Moussa, Tianshu Zhang, Jian Xie, Yifei Li, Tianci Xue, Zeyi Liao, Kai Zhang, Boyuan Zheng, Zhaowei Cai, Viktor Rozgic, Morteza Ziyadi, Huan Sun, Yu Su
- **Publication Year:** 2025
- **Conference / Journal:** *39th Conference on Neural Information Processing Systems (NeurIPS 2025), Track on Datasets and Benchmarks*
- **DOI:** Not listed in source copy
- **Official Publication URL:** https://osu-nlp-group.github.io/Mind2Web-2/
- **Relevance to BENNIE:** Informed multi-source research evaluation rubrics, correctness checks, and source attribution verification (`backend/research/`, `backend/verification/`).

### 21. WebPilot : An Agent Assisted Browser Extension
- **Authors:** Aditya Rawat, Saksham Chaudhary, Sofia Singh, Pintu Kumar Ram
- **Publication Year:** 2026
- **Conference / Journal:** *2026 International Conference on Innovations in Communication, Geoscience and Robotics (ICICGR)* (IEEE)
- **DOI:** `10.1109/ICICGR68236.2026.11600083`
- **Official Publication URL:** https://doi.org/10.1109/ICICGR68236.2026.11600083
- **Relevance to BENNIE:** Informed decoupling the planner from the browser execution surface and designing BENNIE's Manifest V3 Chrome extension handover (`extension/`, `backend/planning/`).

### 22. A survey on large language model based autonomous agents
- **Authors:** Lei Wang, Chen Ma, Xueyang Feng, Zeyu Zhang, Hao Yang, Jingsen Zhang, Zhiyuan Chen, Jiakai Tang, Xu Chen, Yankai Lin, Wayne Xin Zhao, Zhewei Wei, Jirong Wen
- **Publication Year:** 2024
- **Conference / Journal:** *Frontiers of Computer Science*, Vol. 18, Issue 6, Article 186345 (Springer)
- **DOI:** `10.1007/s11704-024-40231-1`
- **Official Publication URL:** https://doi.org/10.1007/s11704-024-40231-1
- **Relevance to BENNIE:** Guided BENNIE's unified Profile–Memory–Planning–Action lifecycle and hallucination guardrails.
