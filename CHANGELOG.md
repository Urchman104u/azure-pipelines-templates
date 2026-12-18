# Changelog

All notable changes to this project are documented here. Versions follow [Semantic Versioning](https://semver.org/):
consuming pipelines pin a tag, so a breaking parameter change means a new major version.

## [1.0.0] - 2026-12-18

### Added
- `ci-cloud-workflow.yml`: build, scan, sign and push to ACR; GitOps promotion to AKS via Argo CD;
  rollout verification; optional APIM import. Per-branch sandbox namespaces.
- `ci-onprem-workflow.yml`: build, scan and deploy to IIS on servers registered in Azure DevOps
  Environments, with backups, health check and automatic restore.
- Step templates: Java (Maven), .NET (Core and Framework), frontend (Vite/Angular), SonarCloud + Trivy
  security scanning, cosign image signing with Azure Key Vault, PR email notice.
- Offline template validator with unit tests; ShellCheck and PSScriptAnalyzer on inline scripts.
- Optional server-side compile check through the Azure DevOps preview API.
- Example service pipelines and an example GitOps repository with an Argo CD ApplicationSet.
