# One-time setup

What an Azure DevOps project and Azure subscription need before a service can extend these templates.
Names below match the examples; use your own.

## 1. Connect Azure DevOps to this GitHub repo

**Project settings → Service connections → New → GitHub.** Name it `github-connection`.
Consuming pipelines reference it as `endpoint:` in `resources.repositories`.

> For the GitOps repo, the connection's identity needs **write** access, because the Promote stage pushes a commit.

## 2. Azure service connections

Create two **Azure Resource Manager** connections. Use **workload identity federation**, which needs no client secret:

| Name | Scope | Roles needed |
|---|---|---|
| `azure-nonprod` | non-prod subscription or RGs | `AcrPush` on the registry, `Azure Kubernetes Service Cluster User` on the cluster, `API Management Service Contributor` on APIM, `Key Vault Crypto User` on the signing key |
| `azure-prod` | prod subscription or RGs | same, on the prod resources |

Inside the cluster, give the same identity a namespaced `Role` that can `get deployments` and `create`/`patch configmaps`.
The PrepareCluster stage checks exactly these permissions before it does anything.

## 3. Environments (approvals live here)

**Pipelines → Environments.**

| Environment | Used by | Configure |
|---|---|---|
| `aks-sandbox` | Cloud Promote stage, non-prod branches | no approvals |
| `aks-prod` | Cloud Promote stage, prod branches | **Approvals and checks → Approvals** (and optionally business hours) |
| `onprem-test`, `onprem-uat`, `onprem-qa`, `onprem-staging`, `onprem-prod` | On-prem Deploy stage | **Add resource → Virtual machines**, run the registration script on each IIS server, and tag it (`iis-test`, `iis-prod` …). Add approvals on `onprem-prod`. |

The registration script installs an agent **on the server** that connects outbound to Azure DevOps over HTTPS. No inbound firewall rule or WinRM is needed.

## 4. Container signing key (cloud path, `signImages: true`)

```bash
az keyvault key create --vault-name kv-signing-prod --name cosign-prod \
  --kty EC --curve P-256 --ops sign verify
```

Give the service connection identity **Key Vault Crypto User**, scoped to that key. Repeat for non-prod.
Publish the public key so clusters and people can verify:

```bash
cosign public-key --key azurekms://kv-signing-prod.vault.azure.net/cosign-prod > cosign-prod.pub
```

## 5. Agents

- **Private AKS / private ACR:** register a self-hosted Linux agent pool **inside the VNet** and pass `agentPool: '<pool name>'`. Install `docker`, `az`, `kubectl`, `kubelogin` and `trivy` on those agents.
- **Everything else** runs on Microsoft-hosted `ubuntu-latest` / `windows-latest`. Trivy is installed on the fly from the signed apt repo.

## 6. GitOps repository and Argo CD

Copy [`examples/gitops-repo`](../examples/gitops-repo) into its own repo. For each service and branch, create
`apps/<service>/<prod | sandbox/<branch>>/deployment.yaml` and make sure the namespace exists.
Apply `argocd/applicationset.yaml` once; Argo CD then creates one Application per folder.

## 7. Optional extras

| Feature | Setup |
|---|---|
| SonarCloud | Install the SonarCloud extension, create a `sonarcloud` service connection, and set `enableSonar: true` plus the project key. Add a branch policy status check to make the quality gate blocking. |
| PR email | Create a variable group with `smtpHost` and secret variables `smtpUsername` / `smtpPassword`, then set `enablePrNotify: true`. Also add a **Service Hook** (*Pull request created*) as the primary notification. |
| APIM import | The service must expose its OpenAPI JSON (Spring Boot + springdoc: `/v3/api-docs`) behind an **internal** LoadBalancer service. |
| Frontend on IIS | Install the IIS URL Rewrite module and ship a `web.config` that rewrites unknown routes to `index.html`. |

## Optional: server-side preview check (GitHub Actions)

[`ado-preview.yml`](../.github/workflows/ado-preview.yml) asks Azure DevOps to *compile* the example pipelines
against the PR's branch of the templates, without running anything.

1. In Azure DevOps, create two pipelines from the example YAML files (they never need to run).
2. In GitHub: **Settings → Secrets and variables → Actions**
   - Secret `ADO_PAT`: a PAT with **Build (Read & execute)** scope only
   - Variables `ADO_ORG_URL`, `ADO_PROJECT`, `ADO_CLOUD_PIPELINE_ID`, `ADO_ONPREM_PIPELINE_ID`
   - Variable `ADO_PREVIEW_ENABLED` = `true`
