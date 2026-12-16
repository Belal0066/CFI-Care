<h1 align="center" style="border-bottom: none">
  <br>
  <img width="250" height="250" alt="CFI-Care_logo" src="https://github.com/user-attachments/assets/f67a4598-f50b-4685-8b2e-8d8548df3ca2" />
  <br>
  🇨 🇫 🇮 ➖ 🇨 🇦 🇷 🇪
</h1>

<h3 align="center">Collaborative Flow of Intelligence for Care</h3>

<p align="center">
  <strong>Tired of repeating your medical history? We're here to fix that.</strong>
</p>

<!-- ================= BADGES ================= -->
<p align="center">
  <!-- Project Status & Info -->
  <img src="https://img.shields.io/badge/Project-Graduation%20Project-blueviolet?style=flat-square" alt="Project Type" />
  <img src="https://img.shields.io/badge/Platform-Web%20%7C%20Mobile-blue?style=flat-square" alt="Platform" />
  <img src="https://img.shields.io/badge/Version-v1.0.0--beta-orange?style=flat-square" alt="Version" />
  <img src="https://img.shields.io/badge/License-Proprietary-red?style=flat-square" alt="License" />

</p>


---

## Key Features
- **Collaborative Health Records**: Git-like version control for medical data with branching and merging.  
- **Intelligence Layer**: A citation-verified clinical RAG copilot (hybrid retrieval, claim auditing, abstains when evidence is missing) and a document-to-FHIR pipeline (VLM-based OCR, LLM extraction, optional human-review gate). Core patient-data models run locally by default. Measured on held-out data: the RAG agent answered 79% of 200 unseen questions correctly (the earlier version: 38.5% by the same automatic score, about 44% when read by hand), and document-to-FHIR reached a field F1 of 0.855 on 200 report images. Details and limits: [ai/README.md](./ai/README.md#measured-results).  
- **Cross-Platform Access**: Web and mobile applications for patients, doctors, and caregivers.  
- **Secure Infrastructure**: Role-based access control (RBAC), encryption, and compliance with FHIR/HL7 standards.  
- **IoT & Wearables Integration**: Continuous health monitoring via Apple HealthKit, Google Health Connect, and smart devices.  
- **Scalable Operations**: Cloud-native deployment with Kubernetes, HAProxy load balancing, and GitOps-ready workflows.  

---

## 📂 Repo Structure
```bash
CFI-Care/
├── backend/        # APIs, authentication, medical records logic
├── frontend/       # Web application
├── mobile/         # Mobile app (Flutter)
├── ai/             # DOC2FHIR (scanned docs → FHIR) + Clinical AI (agentic RAG copilot)
├── infra/          # DevOps, CI/CD, Kubernetes, Docker
├── docs/           # Technical documentation
├── scripts/        # Developer helper scripts
├── security/       # Policies, access control
├── tests/          # Integration tests
└── .github/        # GitHub Actions workflows
````

---

## 👥 Authors & Maintainers

CFI-Care is developed as a graduation project at **Ain Shams University, Faculty of Engineering**.
Supervised by **Dr. Haytham Azmi**.

---

## Development
- **Security infrastructure setup**: see [security/README.md](./security/README.md) for Security notes, Local dev adjustments, and Vault bootstrap steps
- **AI subsystems setup**: see [ai/README.md](./ai/README.md) for the DOC2FHIR document-to-FHIR pipeline, the Clinical AI System (agentic RAG copilot), and how the two relate



