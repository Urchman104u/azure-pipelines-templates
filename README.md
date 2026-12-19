# azure-pipelines-templates

[![ci](https://github.com/Urchman104u/azure-pipelines-templates/actions/workflows/ci.yml/badge.svg)](https://github.com/Urchman104u/azure-pipelines-templates/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Azure Pipelines](https://img.shields.io/badge/Azure_Pipelines-YAML_templates-2560E0?logo=azurepipelines&logoColor=white)
![AKS](https://img.shields.io/badge/AKS-GitOps_with_Argo_CD-326CE5?logo=kubernetes&logoColor=white)
![IIS](https://img.shields.io/badge/IIS-on--prem_deploy-0078D6?logo=windows&logoColor=white)

A reusable **Azure DevOps CI/CD template library**. Each service keeps a short `azure-pipelines.yml`
that **extends** a pinned release of these templates. Building, testing, security scanning, signing and
deployment are written once, reviewed once, and behave the same for every team.

There are two delivery paths:

| Path | For | Deploys with |
|---|---|---|
| **Cloud** ([`ci-cloud-workflow.yml`](templates/ci-cloud-workflow.yml)) | Containerised Java, .NET and frontend services | ACR, then a **GitOps** commit, then **Argo CD** syncs to **AKS**; optional **API Management** import |
| **On-prem** ([`ci-onprem-workflow.yml`](templates/ci-onprem-workflow.yml)) | .NET Framework, modern .NET and static frontends on Windows servers | **Azure DevOps Environments** (agent on each server), then **IIS**, with backup, health check and automatic restore |

![Pipeline architecture](docs/images/pipeline-architecture.png)

## Why it's built this way

- **Extends, not includes.** A service pipeline can't skip the security steps. It only chooses parameters.
- **Pinned versions.** Services reference `ref: refs/tags/v1.x.y`, so a template change never surprises a team.
- **The branch picks the destination at compile time.** `main` goes to prod. Every other branch gets its **own** sandbox namespace and GitOps folder (`orders-dev`, `orders-uat`), so branches never overwrite each other.
- **Images are tracked by digest.** The pipeline scans, signs and deploys `repo@sha256:…`, never a mutable tag. What was scanned is exactly what runs.
- **The pipeline never runs `kubectl apply` for releases.** It commits a digest to Git and Argo CD applies it. Git history is the deployment history, and a rollback is a `git revert`.
- **Security reports and security gates are separate.** Trivy reports everything HIGH and CRITICAL, but only *fixable CRITICAL* findings fail a build, and only on protected branches and PRs. Teams see all the findings without the build being blocked by noise.
- **Production needs approval.** The GitOps commit and the IIS deploy run as **deployment jobs** against Azure DevOps Environments, so prod approvals and checks are enforced by the platform.

## Features

| Area | What the templates do |
|---|---|
| Build | Maven (JDK 8–25, Maven cache, private feeds), .NET Core and .NET Framework (Windows agent chosen automatically), React/Vite and Angular (npm cache) |
| Quality | Unit tests and coverage published to the run; SonarCloud analysis and quality gate (optional) |
| Security | Trivy source scan (dependencies, secrets, IaC misconfig) and image scan; JUnit results in the Tests tab; enforced gate on protected branches |
| Supply chain | cosign signing with an **Azure Key Vault** key (the key never leaves the vault), SLSA-style provenance attestation, immediate `cosign verify` |
| Kubernetes | RBAC pre-flight (`kubectl auth can-i`), ConfigMap from parameters, wait for Argo CD to apply the *exact* digest, `rollout status` |
| APIs | Resolve the internal load balancer IP, fetch the live OpenAPI spec, `az apim api import` |
| On-prem | Artifact checks, idempotent IIS site, pool and app creation, versioned backups, robocopy mirror, health check, **auto-restore** |
| Governance | PR email to a review mailbox (fallback to a Service Hook), approvals through Environments |

## Quick start (consuming pipeline)

```yaml
resources:
  repositories:
    - repository: templates
      type: github
      name: Urchman104u/azure-pipelines-templates
      endpoint: github-connection
      ref: refs/tags/v1.1.0

extends:
  template: templates/ci-cloud-workflow.yml@templates
  parameters:
    serviceName: 'orders-api'
    imageRepository: 'orders-api'
    k8sDeploymentName: 'orders-api'
    appType: 'java'
    javaVersion: '21'
    containerRegistry: 'acrdemoplatform'
```

Full examples:
- [`examples/cloud-service/azure-pipelines.yml`](examples/cloud-service/azure-pipelines.yml): a Java 21 API on AKS, with signing, APIM and Sonar
- [`examples/onprem-service/azure-pipelines.yml`](examples/onprem-service/azure-pipelines.yml): a .NET Framework app on IIS across test, UAT and prod
- [`examples/gitops-repo/`](examples/gitops-repo): the GitOps layout and the Argo CD `ApplicationSet`

[docs/SETUP.md](docs/SETUP.md) lists the one-time Azure DevOps and Azure setup: service connections, environments, the Key Vault key and the agents.

## Repository layout

```
templates/
  ci-cloud-workflow.yml        # orchestrator: containers -> ACR -> GitOps -> AKS (-> APIM)
  ci-onprem-workflow.yml       # orchestrator: artifact -> Environments -> IIS
  steps/
    build-and-analyze.yml      # picks the language build, wraps it in Sonar
    java-build.yml  dotnet-build.yml  frontend-build.yml
    security-scan.yml          # sonar-prepare | sonar-analyze | source-scan | image-scan
    image-sign.yml             # cosign + Azure Key Vault
    pr-notify.yml              # SMTP notice for PRs into protected branches
examples/                      # consuming pipelines + example GitOps repo
tests/
  validate_templates.py        # offline static checks for the templates
  test_validate_templates.py   # unit tests for the validator
.github/workflows/
  ci.yml                       # yamllint, validator, ShellCheck, PSScriptAnalyzer
  ado-preview.yml              # optional: Azure DevOps server-side compile
```

## Testing the templates

Azure DevOps only compiles a template when a pipeline using it is queued. Without checks, a typo
in a parameter name would only show up when another team's pipeline broke. This repo
catches those errors on every pull request:

| Check | Catches |
|---|---|
| `yamllint` | Broken YAML and formatting problems |
| `tests/validate_templates.py` | Undeclared `${{ parameters.x }}`, missing template files, unknown or missing parameters in calls, values outside `values:`, wrong types, duplicate keys |
| 15 unit tests | That the validator itself catches each of those mistakes |
| ShellCheck | Bugs in the inline Bash steps (extracted from the YAML first) |
| PowerShell parser + PSScriptAnalyzer | Syntax errors and bad practice in the IIS deploy script |
| *Optional* Azure DevOps preview API | Real server-side compilation of the examples against the PR branch, without running anything |

Run locally:

```bash
pip install pyyaml yamllint
yamllint .
python tests/validate_templates.py
python -m unittest discover -s tests -v
```

## Design trade-offs

- **GitOps instead of `kubectl apply` from the pipeline.** You get drift correction, an audit trail and easy rollback. The cost is an extra repo and waiting for Argo CD, which the `VerifyRollout` stage handles explicitly.
- **Inline scripts instead of separate `.ps1`/`.sh` files.** Templates stay self-contained: the IIS server never needs to reach GitHub. CI extracts the scripts and lints them, so they're still checked.
- **Report-only gates on sandbox branches.** This keeps feature work moving. The gate is enforced where it matters: on PRs into protected branches and on prod builds.
- **cosign 2.x pinned.** It's stable with Azure Key Vault KMS. Moving to cosign 3 (bundle format) is on the roadmap.

## Used by

- [orders-api](https://github.com/Urchman104u/orders-api): a Node.js service that extends `ci-cloud-workflow.yml`
  and deploys through Argo CD onto [aks-gitops-platform](https://github.com/Urchman104u/aks-gitops-platform).
  Its CI checks its `azure-pipelines.yml` against this repo's parameter contract at the pinned tag.
  Onboarding it surfaced the silent-promotion bug fixed in v1.1.0.

## Roadmap

- [ ] cosign 3 and an admission policy (Kyverno/Ratify) that rejects unsigned images in AKS
- [ ] SBOM generation (Syft) attached as an attestation
- [ ] Workload identity federation for every service connection (no secrets)
- [ ] Blue/green slots for IIS (two physical paths, switch the binding)
- [ ] Canary rollouts using Argo Rollouts

## License

[MIT](LICENSE)
