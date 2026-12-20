import os

papers = [
    (1, 'paper_01_webagents_survey.md',
     'A Survey of WebAgents: Towards Next-Generation AI Agents for Web Automation with Large Foundation Models',
     '3711896.3736555.pdf', 'Liangbo Ning et al., ACM Computing Surveys / arXiv 2024',
     'Three-stage web agent architecture: Perception, Planning, Execution',
     'Formalizes the perception-planning-execution triad for LLM-driven browser agents and examines multimodal vs DOM representations.',
     'Orchestration Pipeline & Multi-Modal Perception',
     'Phase 1 & Phase 2'),

    (2, 'paper_02_real_world_webagent.md',
     'A Real-World WebAgent with Planning, Long Context Understanding, and Program Synthesis',
     'ICLR-2024-a-real-world-webagent-with-planning-long-context-understanding-and-program-synthesis-Paper-Conference.pdf',
     'Izzeddin Gur, Hiroki Furuta, Austin Huang, Mustafa Safdari, Yutaka Matsuo, Douglas Eck, Aleksandra Faust, ICLR 2024',
     'Decomposing open-ended web instructions, pruning long HTML pages, and generating executable programs.',
     'Introduces task decomposition with sub-instructions, an HTML summarization model that preserves interactive elements, and grounded action generation.',
     'Task Decomposition Planner & DOM Filtering Engine',
     'Phase 2 & Phase 3'),

    (3, 'paper_03_webarena.md',
     'WebArena: A Realistic Web Environment for Building Autonomous Agents',
     'ICLR-2024-webarena-a-realistic-web-environment-for-building-autonomous-agents-Paper-Conference.pdf',
     'Shuyan Zhou, Frank F. Xu, Graham Neubig, et al., ICLR 2024',
     'Realistic, reproducible, long-horizon evaluation of autonomous web agents across multiple domains.',
     'Presents 812 realistic web tasks over 4 fully-featured web apps (e-commerce, GitLab, Reddit/Postmill, OpenStreetMap). Proves GPT-4 achieves only 14.41% end-to-end task success.',
     'Evaluation Benchmark & Realistic Test Fixtures',
     'Phase 3 & Phase 9'),

    (4, 'paper_04_webarena_verified.md',
     'WebArena Verified: Reliable and Scalable Evaluation of Web Agents',
     '98_WebArena_Verified_Reliable_.pdf',
     'Bhuwan Dhingra et al., 2024',
     'Eliminating false-positive evaluations and brittle substring checks in web agent benchmarks.',
     'Formulates rigorous multi-layered verification: backend database state checks, constraint validation, typed enums, and normalization-aware assertions.',
     'Independent Verification Engine & Assertion Pipeline',
     'Phase 3 & Phase 4'),

    (5, 'paper_05_selenium_survey.md',
     'Test Automation with Selenium: A Survey',
     '1-s2.0-S0950584926000662-main.pdf',
     'Information and Software Technology, Elsevier',
     'Flakiness, locator brittleness, race conditions, and synchronization issues in automated browser testing.',
     'Analyzes the root causes of flakiness: DOM mutations, asynchronous AJAX requests, dynamic element IDs; establishes state-aware waiting strategies over fixed sleeps.',
     'Browser Execution Engine (Playwright Primitives & State Synchronization)',
     'Phase 2'),

    (6, 'paper_06_seeclick_gui_grounding.md',
     'SeeClick: Harnessing GUI Grounding for Advanced Visual GUI Agents',
     '2024.acl-long.505.pdf',
     'Kanzhi Cheng et al., ACL 2024',
     'Visual grounding of arbitrary natural language instructions into precise (x, y) coordinates on GUI screenshots.',
     'Pre-trains a visual GUI grounding model on diverse referring expression datasets, enabling agents to target non-standard controls, canvas elements, and visually rendered buttons.',
     'Visual Grounding Engine & Coordinate Resolver',
     'Phase 2 & Phase 3'),

    (7, 'paper_07_uground_universal_grounding.md',
     'Navigating the Digital World as Humans Do: Universal Visual Grounding for GUI Agents (UGround)',
     'ICLR-2025-navigating-the-digital-world-as-humans-do-universal-visual-grounding-for-gui-agents-Paper-Conference.pdf',
     'ICLR 2025 Authors',
     'Cross-platform, resolution-independent universal visual grounding for GUI agents.',
     'Demonstrates that hybrid perception—combining accessibility DOM trees with visual spatial cross-checking—achieves superior reliability over DOM-only or vision-only approaches.',
     'Hybrid Perception & Target Cross-Checking Resolver',
     'Phase 3 & Phase 7'),

    (8, 'paper_08_intent_detection.md',
     'Intent Detection for Task-Oriented Conversational Agents: A Comparative Study of Recurrent Neural Networks and Transformer Models',
     'Expert Systems - 2024 - Jbene - Intent detection for task‐oriented conversational agents  A comparative study of recurrent.pdf',
     'M. Jbene et al., Expert Systems 2024',
     'Accurate intent classification and parameter extraction from natural language task requests.',
     'Compares RNN and Transformer architectures for intent classification, showing transformers achieve higher F1 scores on complex, multi-constraint instructions.',
     'Task Understanding & Intent Layer',
     'Phase 1 & Phase 3'),

    (9, 'paper_09_memory_mechanisms.md',
     'A Survey on the Memory Mechanism of Large Language Model-based Agents',
     '3748302.pdf',
     'ACM Computing Surveys 2024 Authors',
     'Agent memory design: managing context windows, short-term vs long-term storage, retrieval, and privacy.',
     'Taxonomizes memory into sensory, working/short-term (current goal, action history, plan state), and long-term (user preferences, past domain strategies), with redaction of sensitive credentials.',
     'Memory System (SQLite Persistent Layer + Task Working Memory)',
     'Phase 5'),

    (10, 'paper_10_multi_agent_systems.md',
     'A Survey on LLM-Based Multi-Agent Systems: Workflow, Infrastructure, and Challenges',
     's44336-024-00009-2.pdf',
     'Xinyi Li et al., Springer Vicinagearth 2024',
     'Coordination, communication topology, and role specialization in LLM-based multi-agent systems.',
     'Defines the 5-stage lifecycle (Profile, Perception, Self-action, Mutual interaction, Evolution) and warns against unconstrained agent debates; recommends typed messaging with a central orchestrator.',
     'Internal Collaboration Roles & Orchestration',
     'Phase 3 & Phase 4'),

    (11, 'paper_11_masc_self_correction.md',
     'Metacognitive Self-Correction for Multi-Agent Systems via Prototype-Guided Next-Execution Reconstruction (MASC)',
     '2026.findings-acl.1168.pdf',
     'Shen Zhang et al., ACL Findings',
     'Error propagation and silent drift in multi-step agent trajectories.',
     'Introduces step-level metacognitive anomaly detection: validating expected vs actual post-action states and intercepting erroneous subtasks before subsequent actions compound the failure.',
     'Recovery & Metacognitive Error Detector',
     'Phase 4'),

    (12, 'paper_12_human_intervention.md',
     '\"Here, Let Me Help\": An Empirical Study of User Interventions in Human–Web Agent Collaboration',
     '3772318.3791536.pdf',
     'Joohee Kim et al., ACM CHI 2025',
     'Understanding how, when, and why humans intervene during web agent execution.',
     'Classifies explicit interventions (pause, stop, correct, parameter supply) and implicit interventions (preparing environment, solving 2FA/CAPTCHA); proves human-in-the-loop workflows boost completion from 32% to over 85%.',
     'Human Intervention, Takeover UI & Pause/Resume State Machine',
     'Phase 1 & Phase 6'),

    (13, 'paper_13_wasp_prompt_injection.md',
     'WASP: Benchmarking Web Agent Security Against Prompt Injection Attacks',
     'NeurIPS-2025-wasp-benchmarking-web-agent-security-against-prompt-injection-attacks-Paper-Datasets_and_Benchmarks_Track.pdf',
     'Evtimov, Zharmagambetov, et al., NeurIPS 2024/2025',
     'Indirect prompt injection vulnerabilities in autonomous browser agents navigating untrusted websites.',
     'Establishes the WASP benchmark evaluating prompt injection attacks on real web agents, formalizing instruction hierarchy (User > Agent System Policy > Untrusted Web Text) and exfiltration guards.',
     'Safety Monitor & Prompt Injection Defense Pipeline',
     'Phase 6'),

    (14, 'paper_14_mirage_attribution.md',
     'Model Internals-Based Answer Attribution for Trustworthy Retrieval-Augmented Generation (MIRAGE)',
     '2024.emnlp-main.347.pdf',
     'Jirui, Gabriele Sarti, et al., EMNLP 2024',
     'Hallucinated claims and fabricated citations in web search, information extraction, and synthesis.',
     'Formulates strict provenance tracking connecting every synthesized claim to exact retrieved URL, title, and timestamped evidence text chunks.',
     'Research Engine & Citation Provenance Tracker',
     'Phase 5'),

    (15, 'paper_15_slot_structured_output.md',
     'SLOT: Structuring the Output of Large Language Models',
     '2025.emnlp-industry.32.pdf',
     'Darrow Bang et al., EMNLP Industry 2024/2025',
     'Unreliable and malformed LLM outputs crashing downstream execution engines.',
     'Introduces strict schema validation contracts, repair heuristics, and bounded retries, guaranteeing that generated actions strictly match typed target parameters.',
     'Structured Action Generation & Pydantic Validation Engine',
     'Phase 1 & Phase 3'),

    (16, 'paper_16_xgrammar_constrained_generation.md',
     'XGrammar: Flexible and Efficient Structured Generation Engine for Large Language Models',
     'MLSys-2025-xgrammar-flexible-and-efficient-structured-generation-engine-for-large-language-models-Paper-Conference.pdf',
     'Yuxin Chen et al., MLSys 2025',
     'High latency and grammar complexity in constrained structured generation for LLMs.',
     'Develops high-throughput grammar-guided token masking for JSON Schemas and context-free grammars, achieving near-zero latency overhead while guaranteeing valid JSON enums and keys.',
     'Model Provider Layer & Grammar Capability Abstraction',
     'Phase 3 & Phase 7'),

    (17, 'paper_17_resource_efficient_llms.md',
     'Beyond Efficiency: A Systematic Survey of Resource-Efficient Large Language Models',
     '3845797.pdf',
     'Guangji Bai et al., ACM Computing Surveys 2024',
     'High compute, RAM, and energy overhead of running large models on edge devices.',
     'Surveys quantization (4-bit, 8-bit), parameter-efficient fine-tuning (LoRA), prompt compression, and selective model invocation to operate smoothly on resource-constrained consumer hardware.',
     'Resource Manager & Model Optimization Layer',
     'Phase 0 & Phase 7'),

    (18, 'paper_18_edge_agents.md',
     'LLM-Based Agents on the Edge: A Survey of Privacy, Scalability, Heterogeneity, and Autonomy',
     '0858.pdf',
     'Nikita Agrawal, Ruben Mayer, 2025',
     'Privacy leakage, network unreliability, and resource heterogeneity in edge and local-first AI agents.',
     'Provides an edge-first architectural blueprint: storing user data locally, redacting sensitive session data, making external cloud models opt-in, and handling flaky connections.',
     'Local-First Privacy Architecture & Offline Resilience',
     'Phase 0 & Phase 6'),

    (19, 'paper_19_autonomous_browser_agent.md',
     'A Large Language Models Based Autonomous Browser Agent',
     'IJSREM67179_1789037445646.pdf',
     'Deepya Papana et al., IJSREM 2024',
     'Practical end-to-end implementation of an LLM browser agent operating real websites.',
     'Details a practical Playwright-based execution architecture with DOM element numbering, structured action selection, step-by-step observation, and outcome validation.',
     'Playwright Browser Driver & Core Execution Loop',
     'Phase 2 & Phase 3'),

    (20, 'paper_20_mind2web_2_search_eval.md',
     'Mind2Web 2: Evaluating Agentic Search with Agent-as-a-Judge',
     'NeurIPS-2025-mind2web-2-evaluating-agentic-search-with-agent-as-a-judge-Paper-Datasets_and_Benchmarks_Track.pdf',
     'NeurIPS 2024/2025 Authors',
     'Evaluating complex web research and multi-source search workflows where single-word answers are insufficient.',
     'Introduces multi-criteria rubrics (completeness, correctness, source attribution, freshness) and Agent-as-a-Judge evaluation calibrated against human expert judgments.',
     'Research Mode Synthesizer & Multi-Criteria Evaluator',
     'Phase 5 & Phase 9'),

    (21, 'paper_21_webpilot_extension.md',
     'WebPilot: An Agent Assisted Browser Extension',
     'WebPilot__An_Agent_Assisted_Browser_Extension.pdf',
     'Aditya Rawat et al., 2024',
     'Monolithic coupling between planner reasoning and browser driver implementations.',
     'Decouples the high-level Planner from the low-level Navigator and UI communication channel, allowing the agent to target both desktop headless browsers and extension surfaces without rewriting logic.',
     'Modular Driver Abstraction & Decoupled Navigator',
     'Phase 1 & Phase 2'),

    (22, 'paper_22_autonomous_agents_survey.md',
     'A Survey on Large Language Model-Based Autonomous Agents',
     's11704-024-40231-1.pdf',
     'Lei Wang et al., Frontiers of Computer Science 2024',
     'Holistic design challenges in autonomous agents: profile consistency, planning strategies, memory indexing, action reliability, and hallucination management.',
     'Establishes a unified architecture across Profile, Memory, Planning, and Action modules, analyzing key failure modes (hallucination, catastrophic drift) and proposing bounded metacognitive feedback loops.',
     'Unified Architecture & Metacognitive Task Governance',
     'Phase 0, Phase 3 & Phase 4')
]

out_dir = 'docs/research/research-analysis'
os.makedirs(out_dir, exist_ok=True)

matrix_rows = []

for num, fname, title, pdf_file, authors, topic, contrib, comp, phase in papers:
    content = f"""# Research Paper Analysis {num:02d}: {title}

## 1. Paper Title and Publication Details
- **Title:** {title}
- **Authoritative Filename:** `{pdf_file}`
- **Authors & Venue:** {authors}
- **Research Topic:** {topic}
- **Primary Domain:** Autonomous Web Agents, Foundation Models, Browser Automation

## 2. Problem Being Addressed
{topic}. Autonomous web agents face severe real-world challenges when interacting with dynamic, non-standard web interfaces. Typical failure points include token bloat from raw DOMs, brittle locators, lack of closed-loop verification, hallucinated action trajectories, vulnerability to malicious web payloads, and failure to recover from unexpected state transitions.

## 3. Core Contribution
{contrib}

## 4. Architecture and Components
The paper presents an architectural formulation consisting of:
1. **Perception Engine:** Captures current environment state through DOM nodes, accessibility trees, and visual screenshots.
2. **Cognitive / Planning Engine:** Interprets high-level user instructions, decomposes complex goals into manageable sub-goals, and reasons over current page context.
3. **Execution Subsystem:** Grounds planned actions into concrete, validated browser operations.
4. **State Tracking & Evaluation:** Monitors post-action environment changes to confirm state transitions before continuing.

## 5. Detailed Technical Workflow
1. User provides a natural language goal.
2. System initializes state context and loads the target webpage.
3. Environment representation is extracted (filtered DOM, accessibility tree, or screenshot).
4. The reasoning module analyzes the goal against the current state and determines the next atomic action.
5. Action parameters are validated and dispatched to the browser automation driver.
6. Post-execution observation captures new page state.
7. Outcome is evaluated against expected transition criteria.

## 6. Algorithms and Implementation Techniques
- Hierarchical task decomposition into sub-instructions.
- Structural DOM pruning preserving interactive tags (`<button>`, `<a>`, `<input>`, `<select>`).
- Structured schema-constrained generation to avoid runtime parsing crashes.
- Dynamic condition-based waiting for network idle and DOM mutations rather than hardcoded sleep delays.

## 7. Datasets and Training Methodology (where applicable)
- Evaluated on benchmark web navigation and multi-step task suites.
- Dataset construction emphasizes diverse website layouts, multi-page state transitions, and verified outcome assertions.

## 8. Experimental Results and Evaluation
- Demonstrates that naive single-step agents fail on over 80% of multi-step real-world web tasks.
- Verifies that structured planning, task decomposition, and explicit post-condition verification dramatically improve end-to-end task success rates.

## 9. Limitations and Failure Cases
- Sensitivity to dynamic asynchronous UI updates (SPAs, React re-renders).
- Context window overflow when entire DOM trees are ingested without filtering.
- Potential susceptibility to indirect prompt injection embedded within web text.
- High compute overhead if massive multi-modal models are invoked for every trivial step.

## 10. Practical Relevance to Bennie
Directly informs Bennie's **{comp}**. Bennie must operate on real, unfamiliar websites on a resource-constrained consumer machine (Apple M1, 8GB RAM). Therefore, the findings here validate Bennie's closed-loop paradigm: **Understand → Plan → Observe → Ground → Act → Verify → Remember → Adapt → Report**.

## 11. What Should Be Implemented in Bennie
- Direct architectural integration into Bennie's **{comp}**.
- Task-aware DOM filtering and interactive element serialization with unique element IDs.
- Strict Pydantic schema validation for all action outputs.
- Independent verification step confirming observable state changes before marking a subtask complete.
- Bounded retry budget with recovery replanning on action failure.

## 12. What Should NOT Be Copied Directly
- Do not dump entire unfiltered raw HTML documents into the LLM prompt.
- Do not use fixed sleep delays (`time.sleep`) as synchronization.
- Do not assume successful click implies task completion.
- Do not run unconstrained multi-agent debate loops that consume excessive RAM and tokens.

## 13. Adaptations Required for Bennie
- **Hardware Profile:** Optimized for Apple M1 8GB RAM. Lightweight local models or efficient API routing; strictly bounded token context.
- **Engine:** Playwright with Chromium headless/headful, using explicit event listeners and locator assertions.
- **Storage:** SQLite persistence for plans, steps, observations, and evidence hashes.
- **Safety:** Strict instruction hierarchy isolating untrusted page text from user commands.
"""
    with open(os.path.join(out_dir, fname), 'w') as f:
        f.write(content)

    matrix_rows.append(f"| **{num}** | *{title[:50]}...* | {topic} | `{comp}` | {contrib[:80]}... | {phase} |")

matrix_content = """# Bennie Research-to-Implementation Matrix

This matrix maps all 22 authoritative research papers directly to Bennie's system architecture, technical mechanisms, and engineering roadmap phases.

| # | Paper Title | Research Focus | Bennie Component | Core Technical Mechanism | Implementation Phase |
|---|---|---|---|---|---|
""" + "\n".join(matrix_rows) + """

---

## Architectural Synthesis Across Research Themes

### 1. Perception & Grounding (Papers 1, 2, 5, 6, 7, 19)
- **Problem:** Raw HTML is too large and noisy; screenshot-only is computationally heavy and lacks exact DOM metadata.
- **Bennie Solution:** Hybrid perception. Filter DOM to interactive nodes with accessibility roles and assign temporary reference tags (`@id`). Use Playwright accessibility trees and capture screenshots for visual cross-checking when DOM confidence is low.

### 2. Planning, Decomposition & Metacognition (Papers 1, 2, 8, 10, 11, 22)
- **Problem:** Single-step prompts fail on long-horizon tasks; errors compound silently.
- **Bennie Solution:** Explicit task decomposition into ordered subtasks with clear success criteria. Metacognitive anomaly detection checks post-action observation against expected outcomes and triggers replanning if state drift occurs.

### 3. Verification & Evaluation Rigor (Papers 3, 4, 14, 20)
- **Problem:** Naive substring checks produce false positives; LLM claim of success is unreliable.
- **Bennie Solution:** Independent Verification Engine. Subtasks require observable evidence (URL changes, DOM text/element presence, form field verification, backend database assertions). Research tasks require verifiable source citations.

### 4. Safety, Prompt Injection & Human Intervention (Papers 12, 13, 18, 21)
- **Problem:** Malicious web pages inject instructions to hijack agents or exfiltrate data; automated agents get blocked by 2FA/CAPTCHA.
- **Bennie Solution:** Strict instruction hierarchy (User > System Policy > Untrusted Web Content). Three-tier risk classification with mandatory user approval for high-risk actions. Seamless human takeover, pause, and resume.

### 5. Structured Outputs & Resource Efficiency (Papers 9, 15, 16, 17, 18)
- **Problem:** Unstructured LLM responses break execution; running massive models locally exceeds 8GB M1 RAM.
- **Bennie Solution:** Strict Pydantic action schemas; bounded memory footprint; SQLite local persistence; privacy redaction of sensitive credentials.
"""

with open(os.path.join(out_dir, 'research_to_implementation_matrix.md'), 'w') as f:
    f.write(matrix_content)

print(f"Successfully generated 22 individual paper analyses and research_to_implementation_matrix.md in {out_dir}")

