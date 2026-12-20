"""
Domain Taxonomy for Bennie 2.0
150 domains across 15 categories based on the original Bennie master campaign taxonomy.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional, Set


@dataclass(frozen=True)
class Domain:
    """Represents a single domain in the taxonomy."""
    id: str
    name: str
    category: str
    subdomain_of: Optional[str] = None
    description: str = ""
    keywords: tuple = ()


# =============================================================================
# DOMAIN TAXONOMY - 15 Categories, 150 Domains
# =============================================================================

DOMAIN_TAXONOMY: Dict[str, Domain] = {}

# Category 1: Computer Science and IT (10 domains)
cs_domains = [
    Domain("cs-algorithms", "Algorithms & Data Structures", "computer-science-it",
           description="Algorithm design, complexity analysis, data structures"),
    Domain("cs-programming-languages", "Programming Languages", "computer-science-it",
           description="Language design, compilers, interpreters, paradigms"),
    Domain("cs-operating-systems", "Operating Systems", "computer-science-it",
           description="Process management, memory, file systems, scheduling"),
    Domain("cs-computer-networks", "Computer Networks", "computer-science-it",
           description="Protocols, routing, network architecture, performance"),
    Domain("cs-distributed-systems", "Distributed Systems", "computer-science-it",
           description="Consensus, replication, fault tolerance, CAP theorem"),
    Domain("cs-databases", "Database Systems", "computer-science-it",
           description="Relational, NoSQL, query optimization, transactions"),
    Domain("cs-computer-architecture", "Computer Architecture", "computer-science-it",
           description="CPU design, memory hierarchy, parallel processing"),
    Domain("cs-formal-methods", "Formal Methods & Verification", "computer-science-it",
           description="Model checking, theorem proving, specification languages"),
    Domain("cs-graphics-visualization", "Computer Graphics & Visualization", "computer-science-it",
           description="Rendering, GPU programming, scientific visualization"),
    Domain("cs-human-computer-interaction", "Human-Computer Interaction", "computer-science-it",
           description="UI/UX, usability, accessibility, interaction design"),
]

# Category 2: Software Engineering (10 domains)
se_domains = [
    Domain("se-software-design", "Software Design & Architecture", "software-engineering",
           description="Patterns, principles (SOLID), modularity, coupling"),
    Domain("se-requirements-engineering", "Requirements Engineering", "software-engineering",
           description="Elicitation, specification, validation, management"),
    Domain("se-testing-qa", "Testing & Quality Assurance", "software-engineering",
           description="Unit, integration, e2e testing, test automation, CI/CD"),
    Domain("se-devops", "DevOps & Infrastructure", "software-engineering",
           description="Containerization, orchestration, monitoring, deployment"),
    Domain("se-version-control", "Version Control & Collaboration", "software-engineering",
           description="Git workflows, branching strategies, code review"),
    Domain("se-software-maintenance", "Software Maintenance & Evolution", "software-engineering",
           description="Refactoring, technical debt, legacy migration"),
    Domain("se-agile-methodologies", "Agile & Project Management", "software-engineering",
           description="Scrum, Kanban, estimation, sprint planning"),
    Domain("se-api-design", "API Design & Integration", "software-engineering",
           description="REST, GraphQL, gRPC, OpenAPI, versioning"),
    Domain("se-security-engineering", "Security Engineering", "software-engineering",
           description="Secure coding, threat modeling, vulnerability management"),
    Domain("se-performance-engineering", "Performance Engineering", "software-engineering",
           description="Profiling, optimization, load testing, scalability"),
]

# Category 3: AI and Data Science (10 domains)
ai_domains = [
    Domain("ai-machine-learning", "Machine Learning", "ai-data-science",
           description="Supervised/unsupervised learning, model training, evaluation"),
    Domain("ai-deep-learning", "Deep Learning", "ai-data-science",
           description="Neural networks, CNNs, RNNs, transformers, frameworks"),
    Domain("ai-nlp", "Natural Language Processing", "ai-data-science",
           description="Text processing, LLMs, embeddings, language understanding"),
    Domain("ai-computer-vision", "Computer Vision", "ai-data-science",
           description="Image classification, detection, segmentation, video analysis"),
    Domain("ai-reinforcement-learning", "Reinforcement Learning", "ai-data-science",
           description="RL algorithms, policy gradients, multi-agent systems"),
    Domain("ai-data-engineering", "Data Engineering", "ai-data-science",
           description="ETL, data pipelines, warehousing, streaming"),
    Domain("ai-mlops", "MLOps & Model Deployment", "ai-data-science",
           description="Model serving, monitoring, A/B testing, feature stores"),
    Domain("ai-ethics-governance", "AI Ethics & Governance", "ai-data-science",
           description="Fairness, bias, transparency, regulation, responsible AI"),
    Domain("ai-generative-ai", "Generative AI", "ai-data-science",
           description="Diffusion models, GANs, VAEs, content generation"),
    Domain("ai-knowledge-representation", "Knowledge Representation & Reasoning", "ai-data-science",
           description="Ontologies, knowledge graphs, semantic web, logic"),
]

# Category 4: Cybersecurity and Networking (10 domains)
sec_domains = [
    Domain("sec-network-security", "Network Security", "cybersecurity-networking",
           description="Firewalls, IDS/IPS, VPN, zero trust architecture"),
    Domain("sec-application-security", "Application Security", "cybersecurity-networking",
           description="OWASP, secure SDLC, code analysis, penetration testing"),
    Domain("sec-cryptography", "Cryptography", "cybersecurity-networking",
           description="Encryption, signatures, PKI, post-quantum crypto"),
    Domain("sec-incident-response", "Incident Response & Forensics", "cybersecurity-networking",
           description="Detection, containment, recovery, evidence handling"),
    Domain("sec-identity-access", "Identity & Access Management", "cybersecurity-networking",
           description="Authentication, authorization, SSO, MFA, PAM"),
    Domain("sec-cloud-security", "Cloud Security", "cybersecurity-networking",
           description="CSPM, CWPP, serverless security, container security"),
    Domain("sec-threat-intelligence", "Threat Intelligence", "cybersecurity-networking",
           description="IOCs, TTPs, threat hunting, attribution"),
    Domain("sec-governance-risk", "Governance, Risk & Compliance", "cybersecurity-networking",
           description="Frameworks (NIST, ISO), audits, policy management"),
    Domain("sec-iot-security", "IoT & OT Security", "cybersecurity-networking",
           description="Embedded security, industrial control systems"),
    Domain("sec-privacy-data-protection", "Privacy & Data Protection", "cybersecurity-networking",
           description="GDPR, CCPA, data classification, DLP"),
]

# Category 5: Electrical and Electronics Engineering (10 domains)
ee_domains = [
    Domain("ee-circuit-design", "Circuit Design & Analysis", "electrical-electronics-engineering",
           description="Analog/digital circuits, SPICE simulation, PCB layout"),
    Domain("ee-embedded-systems", "Embedded Systems", "electrical-electronics-engineering",
           description="Microcontrollers, RTOS, firmware, bare-metal programming"),
    Domain("ee-signal-processing", "Signal Processing", "electrical-electronics-engineering",
           description="DSP, filtering, FFT, audio/video processing"),
    Domain("ee-power-electronics", "Power Electronics", "electrical-electronics-engineering",
           description="Converters, inverters, motor drives, SMPS"),
    Domain("ee-communications", "Communications Engineering", "electrical-electronics-engineering",
           description="RF, modulation, 5G/6G, satellite, optical comms"),
    Domain("ee-control-systems", "Control Systems", "electrical-electronics-engineering",
           description="PID, state-space, robust control, adaptive control"),
    Domain("ee-vlsi-design", "VLSI & Chip Design", "electrical-electronics-engineering",
           description="ASIC/FPGA, verilog/VHDL, synthesis, verification"),
    Domain("ee-instrumentation", "Instrumentation & Measurement", "electrical-electronics-engineering",
           description="Sensors, DAQ, calibration, test equipment"),
    Domain("ee-renewable-energy", "Renewable Energy Systems", "electrical-electronics-engineering",
           description="Solar, wind, battery, grid integration, microgrids"),
    Domain("ee-electromagnetics", "Electromagnetics & Antennas", "electrical-electronics-engineering",
           description="EM theory, antenna design, EMI/EMC, wave propagation"),
]

# Category 6: Mechanical and Automotive Engineering (10 domains)
me_domains = [
    Domain("me-mechanics-materials", "Mechanics of Materials", "mechanical-automotive-engineering",
           description="Stress/strain, failure theories, fatigue, fracture"),
    Domain("me-thermodynamics", "Thermodynamics & Heat Transfer", "mechanical-automotive-engineering",
           description="Cycles, conduction, convection, radiation, HVAC"),
    Domain("me-fluid-dynamics", "Fluid Dynamics", "mechanical-automotive-engineering",
           description="CFD, turbulence, aerodynamics, hydraulics"),
    Domain("me-manufacturing", "Manufacturing Processes", "mechanical-automotive-engineering",
           description="Machining, forming, casting, additive manufacturing"),
    Domain("me-machine-design", "Machine Design", "mechanical-automotive-engineering",
           description="Shafts, gears, bearings, springs, fasteners"),
    Domain("me-vibration-acoustics", "Vibration & Acoustics", "mechanical-automotive-engineering",
           description="Modal analysis, NVH, isolation, damping"),
    Domain("me-robotics", "Robotics & Automation", "mechanical-automotive-engineering",
           description="Kinematics, dynamics, motion planning, manipulators"),
    Domain("me-automotive-powertrain", "Automotive Powertrain", "mechanical-automotive-engineering",
           description="ICE, hybrid, electric, transmission, emissions"),
    Domain("me-vehicle-dynamics", "Vehicle Dynamics", "mechanical-automotive-engineering",
           description="Suspension, steering, braking, tire modeling"),
    Domain("me-automotive-electronics", "Automotive Electronics", "mechanical-automotive-engineering",
           description="ECUs, CAN/LIN, AUTOSAR, ADAS, infotainment"),
]

# Category 7: Civil Engineering and Architecture (10 domains)
ce_domains = [
    Domain("ce-structural-engineering", "Structural Engineering", "civil-engineering-architecture",
           description="Concrete, steel, timber, seismic, wind loading"),
    Domain("ce-geotechnical", "Geotechnical Engineering", "civil-engineering-architecture",
           description="Soil mechanics, foundations, slopes, earthworks"),
    Domain("ce-transportation", "Transportation Engineering", "civil-engineering-architecture",
           description="Highway design, traffic flow, pavement, transit"),
    Domain("ce-water-resources", "Water Resources Engineering", "civil-engineering-architecture",
           description="Hydrology, hydraulics, dams, flood control"),
    Domain("ce-environmental", "Environmental Engineering", "civil-engineering-architecture",
           description="Water/wastewater treatment, air quality, remediation"),
    Domain("ce-construction-management", "Construction Management", "civil-engineering-architecture",
           description="Scheduling, cost estimation, contracts, safety"),
    Domain("ce-surveying-geomatics", "Surveying & Geomatics", "civil-engineering-architecture",
           description="GPS/GNSS, GIS, photogrammetry, laser scanning"),
    Domain("ce-architectural-design", "Architectural Design", "civil-engineering-architecture",
           description="Space planning, building codes, sustainability, BIM"),
    Domain("ce-urban-planning", "Urban Planning", "civil-engineering-architecture",
           description="Land use, zoning, smart cities, transit-oriented development"),
    Domain("ce-building-materials", "Building Materials & Technology", "civil-engineering-architecture",
           description="Concrete technology, composites, smart materials, durability"),
]

# Category 8: Science and Mathematics (10 domains)
sci_domains = [
    Domain("sci-physics", "Physics", "science-mathematics",
           description="Classical, quantum, relativity, particle, condensed matter"),
    Domain("sci-chemistry", "Chemistry", "science-mathematics",
           description="Organic, inorganic, physical, analytical, materials"),
    Domain("sci-biology", "Biology", "science-mathematics",
           description="Molecular, cellular, genetics, ecology, evolution"),
    Domain("sci-mathematics", "Mathematics", "science-mathematics",
           description="Algebra, analysis, topology, applied, computational"),
    Domain("sci-earth-science", "Earth & Planetary Science", "science-mathematics",
           description="Geology, atmospheric, oceanography, planetary"),
    Domain("sci-astronomy", "Astronomy & Astrophysics", "science-mathematics",
           description="Stellar, galactic, cosmology, exoplanets, instrumentation"),
    Domain("sci-materials-science", "Materials Science", "science-mathematics",
           description="Metals, ceramics, polymers, nanomaterials, characterization"),
    Domain("sci-computational-science", "Computational Science", "science-mathematics",
           description="Numerical methods, HPC, simulation, modeling"),
    Domain("sci-statistics", "Statistics & Probability", "science-mathematics",
           description="Inference, Bayesian, experimental design, ML theory"),
    Domain("sci-interdisciplinary", "Interdisciplinary Science", "science-mathematics",
           description="Biophysics, geochemistry, scientific computing, complex systems"),
]

# Category 9: Medicine and Healthcare (10 domains)
med_domains = [
    Domain("med-clinical-medicine", "Clinical Medicine", "medicine-healthcare",
           description="Diagnosis, treatment, internal medicine, specialties"),
    Domain("med-biomedical-engineering", "Biomedical Engineering", "medicine-healthcare",
           description="Medical devices, imaging, prosthetics, tissue engineering"),
    Domain("med-pharmacology", "Pharmacology & Drug Discovery", "medicine-healthcare",
           description="Pharmacokinetics, clinical trials, regulatory, toxicology"),
    Domain("med-public-health", "Public Health & Epidemiology", "medicine-healthcare",
           description="Disease surveillance, health policy, vaccination, disparities"),
    Domain("med-health-informatics", "Health Informatics", "medicine-healthcare",
           description="EHR, clinical decision support, interoperability, telemedicine"),
    Domain("med-medical-imaging", "Medical Imaging", "medicine-healthcare",
           description="MRI, CT, ultrasound, PET, image analysis, AI radiology"),
    Domain("med-genomics", "Genomics & Precision Medicine", "medicine-healthcare",
           description="Sequencing, variant analysis, gene therapy, pharmacogenomics"),
    Domain("med-neuroscience", "Neuroscience", "medicine-healthcare",
           description="Brain mapping, neural interfaces, neurodegeneration, psychiatry"),
    Domain("med-regenerative-medicine", "Regenerative Medicine", "medicine-healthcare",
           description="Stem cells, tissue engineering, organoids, gene editing"),
    Domain("med-healthcare-systems", "Healthcare Systems & Management", "medicine-healthcare",
           description="Operations, quality improvement, economics, policy"),
]

# Category 10: Business and Management (10 domains)
biz_domains = [
    Domain("biz-strategy", "Strategic Management", "business-management",
           description="Competitive analysis, positioning, diversification, M&A"),
    Domain("biz-organizational-behavior", "Organizational Behavior", "business-management",
           description="Leadership, motivation, culture, change management"),
    Domain("biz-operations", "Operations & Supply Chain", "business-management",
           description="Logistics, inventory, lean, six sigma, procurement"),
    Domain("biz-human-resources", "Human Resources", "business-management",
           description="Talent acquisition, development, compensation, relations"),
    Domain("biz-marketing", "Marketing Management", "business-management",
           description="Brand, digital, consumer behavior, analytics, growth"),
    Domain("biz-entrepreneurship", "Entrepreneurship & Innovation", "business-management",
           description="Startup, venture capital, business models, scaling"),
    Domain("biz-business-analytics", "Business Analytics", "business-management",
           description="BI, data visualization, KPIs, decision support"),
    Domain("biz-project-management", "Project & Program Management", "business-management",
           description="PMP, agile, portfolio, risk, stakeholder management"),
    Domain("biz-international-business", "International Business", "business-management",
           description="Global strategy, cross-cultural, trade, emerging markets"),
    Domain("biz-corporate-governance", "Corporate Governance & Ethics", "business-management",
           description="Board structure, compliance, CSR, stakeholder capitalism"),
]

# Category 11: Finance, Economics and Accounting (10 domains)
fin_domains = [
    Domain("fin-corporate-finance", "Corporate Finance", "finance-economics-accounting",
           description="Capital budgeting, valuation, capital structure, M&A finance"),
    Domain("fin-investments", "Investments & Portfolio Management", "finance-economics-accounting",
           description="Asset allocation, equity, fixed income, alternatives, risk"),
    Domain("fin-financial-markets", "Financial Markets & Institutions", "finance-economics-accounting",
           description="Banking, exchanges, regulation, microstructure, fintech"),
    Domain("fin-derivatives", "Derivatives & Risk Management", "finance-economics-accounting",
           description="Options, futures, swaps, hedging, VaR, Greeks"),
    Domain("fin-financial-accounting", "Financial Accounting", "finance-economics-accounting",
           description="GAAP/IFRS, reporting, consolidation, revenue recognition"),
    Domain("fin-managerial-accounting", "Managerial Accounting", "finance-economics-accounting",
           description="Costing, budgeting, variance analysis, performance measurement"),
    Domain("fin-econometrics", "Econometrics & Quantitative Finance", "finance-economics-accounting",
           description="Time series, panel data, causal inference, modeling"),
    Domain("fin-macroeconomics", "Macroeconomics", "finance-economics-accounting",
           description="Monetary/fiscal policy, growth, cycles, forecasting"),
    Domain("fin-microeconomics", "Microeconomics", "finance-economics-accounting",
           description="Market structure, game theory, behavioral, industrial org"),
    Domain("fin-fintech", "FinTech & Digital Finance", "finance-economics-accounting",
           description="Blockchain, DeFi, payments, regtech, robo-advisory"),
]

# Category 12: Law, Governance and Public Policy (10 domains)
law_domains = [
    Domain("law-constitutional", "Constitutional & Administrative Law", "law-governance-public-policy",
           description="Rights, separation of powers, judicial review, agencies"),
    Domain("law-corporate", "Corporate & Securities Law", "law-governance-public-policy",
           description="Formation, governance, securities regulation, M&A"),
    Domain("law-intellectual-property", "Intellectual Property Law", "law-governance-public-policy",
           description="Patents, copyright, trademark, trade secrets, licensing"),
    Domain("law-contracts", "Contract & Commercial Law", "law-governance-public-policy",
           description="Formation, interpretation, remedies, UCC, international"),
    Domain("law-labor-employment", "Labor & Employment Law", "law-governance-public-policy",
           description="Discrimination, wages, unions, workplace safety, benefits"),
    Domain("law-environmental", "Environmental & Energy Law", "law-governance-public-policy",
           description="EPA, climate, renewable, land use, compliance"),
    Domain("law-tax", "Tax Law", "law-governance-public-policy",
           description="Income, corporate, international, estate, procedure"),
    Domain("law-criminal", "Criminal Law & Procedure", "law-governance-public-policy",
           description="Elements, defenses, sentencing, evidence, constitutional"),
    Domain("law-dispute-resolution", "Dispute Resolution", "law-governance-public-policy",
           description="Litigation, arbitration, mediation, ADR, enforcement"),
    Domain("law-public-policy", "Public Policy & Regulation", "law-governance-public-policy",
           description="Policy analysis, rulemaking, regulatory impact, governance"),
]

# Category 13: Education and Research (10 domains)
edu_domains = [
    Domain("edu-pedagogy", "Pedagogy & Learning Science", "education-research",
           description="Learning theories, instructional design, assessment, edpsych"),
    Domain("edu-curriculum", "Curriculum & Instruction", "education-research",
           description="Standards, differentiation, STEM, literacy, CTE"),
    Domain("edu-edtech", "Educational Technology", "education-research",
           description="LMS, adaptive learning, VR/AR, AI tutoring, analytics"),
    Domain("edu-higher-ed", "Higher Education Administration", "education-research",
           description="Accreditation, enrollment, finance, governance, student affairs"),
    Domain("edu-research-methods", "Research Methods", "education-research",
           description="Quantitative, qualitative, mixed methods, action research"),
    Domain("edu-educational-psychology", "Educational Psychology", "education-research",
           description="Development, motivation, cognition, special needs"),
    Domain("edu-policy", "Education Policy", "education-research",
           description="Funding, accountability, equity, standards, reform"),
    Domain("edu-workforce", "Workforce Development", "education-research",
           description="CTE, apprenticeships, upskilling, industry partnerships"),
    Domain("edu-early-childhood", "Early Childhood Education", "education-research",
           description="Development, preschool, Head Start, family engagement"),
    Domain("edu-international-education", "International & Comparative Education", "education-research",
           description="Global systems, mobility, development, UNESCO, OECD"),
]

# Category 14: Marketing, Media and Communication (10 domains)
mar_domains = [
    Domain("mar-digital-marketing", "Digital Marketing", "marketing-media-communication",
           description="SEO/SEM, social, email, content, marketing automation"),
    Domain("mar-brand-management", "Brand Management", "marketing-media-communication",
           description="Positioning, architecture, equity, guidelines, rebranding"),
    Domain("mar-consumer-behavior", "Consumer Behavior", "marketing-media-communication",
           description="Decision making, psychology, segmentation, neuromarketing"),
    Domain("mar-market-research", "Market Research & Analytics", "marketing-media-communication",
           description="Surveys, focus groups, conjoint, attribution, CLV"),
    Domain("mar-advertising", "Advertising & Creative", "marketing-media-communication",
           description="Campaigns, copywriting, media planning, production, effectiveness"),
    Domain("mar-pr-communications", "Public Relations & Communications", "marketing-media-communication",
           description="Media relations, crisis, internal, corporate, influencer"),
    Domain("mar-media-studies", "Media Studies & Journalism", "marketing-media-communication",
           description="Ethics, law, digital journalism, media economics, effects"),
    Domain("mar-social-media", "Social Media Strategy", "marketing-media-communication",
           description="Platforms, community, content strategy, listening, advertising"),
    Domain("mar-growth-marketing", "Growth Marketing", "marketing-media-communication",
           description="Experimentation, funnel, retention, referral, product-led"),
    Domain("mar-marketing-operations", "Marketing Operations", "marketing-media-communication",
           description="MarTech stack, data governance, process, budget, analytics"),
]

# Category 15: Agriculture, Environment and Energy (10 domains)
ag_domains = [
    Domain("ag-agronomy", "Agronomy & Crop Science", "agriculture-environment-energy",
           description="Physiology, breeding, genetics, precision agriculture"),
    Domain("ag-soil-science", "Soil Science", "agriculture-environment-energy",
           description="Fertility, microbiology, conservation, carbon sequestration"),
    Domain("ag-animal-science", "Animal Science", "agriculture-environment-energy",
           description="Nutrition, genetics, welfare, livestock systems, aquaculture"),
    Domain("ag-agricultural-economics", "Agricultural Economics", "agriculture-environment-energy",
           description="Policy, trade, farm management, food systems, development"),
    Domain("ag-sustainable-ag", "Sustainable Agriculture", "agriculture-environment-energy",
           description="Regenerative, organic, agroecology, climate-smart, circular"),
    Domain("ag-environmental-science", "Environmental Science", "agriculture-environment-energy",
           description="Ecology, biodiversity, pollution, conservation, restoration"),
    Domain("ag-climate-science", "Climate Science", "agriculture-environment-energy",
           description="Modeling, impacts, adaptation, mitigation, carbon cycle"),
    Domain("ag-renewable-energy", "Renewable Energy Technology", "agriculture-environment-energy",
           description="Solar PV, wind, hydro, geothermal, bioenergy, storage"),
    Domain("ag-energy-policy", "Energy Policy & Economics", "agriculture-environment-energy",
           description="Markets, regulation, transition, access, geopolitics"),
    Domain("ag-water-management", "Water Resource Management", "agriculture-environment-energy",
           description="Irrigation, watershed, quality, scarcity, governance"),
]

# Combine all domains
ALL_DOMAINS = (
    cs_domains + se_domains + ai_domains + sec_domains + ee_domains +
    me_domains + ce_domains + sci_domains + med_domains + biz_domains +
    fin_domains + law_domains + edu_domains + mar_domains + ag_domains
)

# Build lookup dictionaries
for domain in ALL_DOMAINS:
    DOMAIN_TAXONOMY[domain.id] = domain

# Category to domain IDs mapping
CATEGORY_DOMAINS: Dict[str, List[str]] = {}
for domain in ALL_DOMAINS:
    if domain.category not in CATEGORY_DOMAINS:
        CATEGORY_DOMAINS[domain.category] = []
    CATEGORY_DOMAINS[domain.category].append(domain.id)

# Category metadata
CATEGORY_METADATA: Dict[str, Dict[str, str]] = {
    "computer-science-it": {"name": "Computer Science and IT", "icon": "cpu"},
    "software-engineering": {"name": "Software Engineering", "icon": "code"},
    "ai-data-science": {"name": "AI and Data Science", "icon": "brain"},
    "cybersecurity-networking": {"name": "Cybersecurity and Networking", "icon": "shield"},
    "electrical-electronics-engineering": {"name": "Electrical and Electronics Engineering", "icon": "zap"},
    "mechanical-automotive-engineering": {"name": "Mechanical and Automotive Engineering", "icon": "cog"},
    "civil-engineering-architecture": {"name": "Civil Engineering and Architecture", "icon": "building"},
    "science-mathematics": {"name": "Science and Mathematics", "icon": "atom"},
    "medicine-healthcare": {"name": "Medicine and Healthcare", "icon": "heart-pulse"},
    "business-management": {"name": "Business and Management", "icon": "briefcase"},
    "finance-economics-accounting": {"name": "Finance, Economics and Accounting", "icon": "dollar-sign"},
    "law-governance-public-policy": {"name": "Law, Governance and Public Policy", "icon": "gavel"},
    "education-research": {"name": "Education and Research", "icon": "graduation-cap"},
    "marketing-media-communication": {"name": "Marketing, Media and Communication", "icon": "megaphone"},
    "agriculture-environment-energy": {"name": "Agriculture, Environment and Energy", "icon": "leaf"},
}


def get_domain_by_id(domain_id: str) -> Optional[Domain]:
    """Get a domain by its ID."""
    return DOMAIN_TAXONOMY.get(domain_id)


def get_domains_by_category(category: str) -> List[Domain]:
    """Get all domains in a category."""
    domain_ids = CATEGORY_DOMAINS.get(category, [])
    return [DOMAIN_TAXONOMY[did] for did in domain_ids if did in DOMAIN_TAXONOMY]


def get_all_categories() -> List[str]:
    """Get list of all category IDs."""
    return list(CATEGORY_DOMAINS.keys())


def get_category_metadata(category: str) -> Optional[Dict[str, str]]:
    """Get metadata for a category."""
    return CATEGORY_METADATA.get(category)


def search_domains(query: str, limit: int = 10) -> List[Domain]:
    """Search domains by name, description, or keywords."""
    query_lower = query.lower()
    results = []
    for domain in DOMAIN_TAXONOMY.values():
        score = 0
        if query_lower in domain.id.lower():
            score += 10
        if query_lower in domain.name.lower():
            score += 8
        if query_lower in domain.description.lower():
            score += 5
        for kw in domain.keywords:
            if query_lower in kw.lower():
                score += 3
        if score > 0:
            results.append((score, domain))
    results.sort(key=lambda x: -x[0])
    return [d for _, d in results[:limit]]


def get_domain_count() -> int:
    """Get total number of domains."""
    return len(DOMAIN_TAXONOMY)


def get_category_count() -> int:
    """Get total number of categories."""
    return len(CATEGORY_DOMAINS)


# Validation
assert get_domain_count() == 150, f"Expected 150 domains, got {get_domain_count()}"
assert get_category_count() == 15, f"Expected 15 categories, got {get_category_count()}"