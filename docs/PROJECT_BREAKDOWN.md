# Project breakdown: azure-pipelines-templates

A guide to explaining this project clearly in an interview, from a 30-second pitch down to line-level detail.

---

## 1. The 30-second pitch

> "I built a reusable CI/CD template library for Azure DevOps. A service's pipeline is a short file, mostly parameters:
> it *extends* a pinned release of my templates and fills in parameters. The templates handle the rest:
> building Java, .NET or frontend code, running tests, SonarCloud and Trivy scans, building and signing a
> container image with a key in Azure Key Vault, and deploying it. Cloud services go to AKS through
> GitOps with Argo CD. Legacy apps go to on-prem IIS servers through Azure DevOps Environments, with
> backups and automatic rollback. The template repo also tests itself: I wrote a validator that catches
> template mistakes on every pull request, before they can break anyone's pipeline."

## 2. The problem it solves

Without shared templates, every team copies and edits its own pipeline. Over time this causes:

- **Drift.** Fifty pipelines, fifty slightly different ways to build and deploy.
- **Security gaps.** One team forgets the vulnerability scan, another deploys a mutable `:latest` tag.
- **Slow change.** Upgrading a scanner or a JDK version means editing every repo.
- **Audit pain.** No single answer to "what exactly ran before this went to production?"

A template library fixes these: platform logic is written once, versioned like code and **enforced**
through `extends`.

## 3. Architecture in one picture

![Pipeline architecture](images/pipeline-architecture.png)

**Three repositories are involved:**

| Repo | Owner | Contains |
|---|---|---|
| `azure-pipelines-templates` (this one) | Platform / DevOps team | All the build, scan, sign and deploy logic |
| Service repo (e.g. `orders-api`) | Product team | App code, Dockerfile, a short `azure-pipelines.yml` |
| GitOps repo (`gitops-manifests`) | Shared | Kubernetes manifests; the source of truth Argo CD syncs from |

## 4. Key concepts you must be able to explain

### 4.1 `extends` vs `template` include
- An **include** (`- template: x.yml` inside steps) lets the caller add anything around it.
- **`extends`** makes the template the *outer shell*. The service pipeline can only pass parameters, so
  it can't remove the security scan. Azure DevOps can also **require** that pipelines extend an
  approved template (an environment check called "Required template").

### 4.2 Compile time vs runtime
Azure Pipelines evaluates YAML in two phases. This is the concept interviewers probe most.

| Syntax | When | Used here for |
|---|---|---|
| `${{ }}` template expressions | Compile time, before the run starts | Picking prod or sandbox from the branch name, generating only the matching Deploy stage, choosing Windows vs Linux agents, `if`/`else`/`each` |
| `$( )` macro variables | Runtime, just before a task runs | Values like `$(imageName)` inside scripts and task inputs |
| `$[ ]` runtime expressions | Runtime, at job/stage start | Reading the image digest output by the Build stage: `$[ stageDependencies.Build.BuildScanSignPush.outputs['PushImage.IMAGE_DIGEST'] ]` |

Example: the on-prem template loops over `environments` with `${{ each }}` and emits a Deploy stage
**only** for the entry whose `branches` list contains the current branch. A feature branch therefore has
no Deploy stage at all; it isn't merely skipped.

### 4.3 Digest, not tag
`orders-api:123` is a tag and can be re-pointed. `orders-api@sha256:…` is the content hash and can't change.
The pipeline:
1. pushes the image and reads the digest back from ACR,
2. signs **that digest**,
3. writes **that digest** into the GitOps manifest,
4. waits until the cluster is running **that digest**.

So the image that was scanned is provably the image that was signed and the image that runs.

### 4.4 GitOps with Argo CD
The pipeline never runs `kubectl apply` to release. It edits one line in `deployment.yaml` in the GitOps
repo and pushes. Argo CD watches that repo and syncs the cluster. The benefits:
- **Audit trail:** every deployment is a commit (who, what, when).
- **Rollback:** `git revert`.
- **Drift correction:** if someone edits the cluster by hand, Argo CD puts it back (`selfHeal: true`).
- **Smaller blast radius:** CI doesn't need cluster-admin rights; it only needs Git write access plus read-only checks.

Because several services push to the same GitOps repo, the push uses **rebase-and-retry** (5 attempts
with jitter). The commit message contains both `[skip ci]` (GitHub) and `***NO_CI***` (Azure Repos) so
it doesn't trigger pipelines in a loop.

### 4.5 Per-branch sandboxes
Non-prod branches deploy to `<prefix>-<branch>` namespaces and `sandbox/<branch>` GitOps folders, so
`dev` and `uat` can be deployed at the same time without overwriting each other. The Argo CD
**ApplicationSet** uses a Git-directory generator, so a new folder automatically becomes a new Application.

### 4.6 Security: report vs gate
`security-scan.yml` runs Trivy twice:
- **Report:** HIGH and CRITICAL, never fails the build, and is also published as JUnit so findings show in the Tests tab.
- **Gate:** CRITICAL only, **fixable only** (`--ignore-unfixed`), and it fails the build only when enforced: every PR, PR candidate images, and builds on `securityGateBranches` (main/prod).

*Why:* blocking on everything (including CVEs with no fix yet) teaches teams to ignore or bypass the scanner.
This design gives full visibility and blocks only where blocking is fair and useful. Exceptions go in
`.trivyignore` with a reason and an expiry date.

### 4.7 Image signing with Azure Key Vault
cosign signs with `azurekms://<vault>/<key>`. The private key **never leaves Key Vault**, and the
pipeline identity only has `sign` permission on that one key. After signing, the pipeline runs
`cosign verify` straight away, so a broken signing setup fails loudly instead of silently producing
unsigned images. It also attaches a provenance attestation (pipeline, run ID, commit, branch).
The next step (on the roadmap) is an admission policy in AKS that rejects unsigned images.

### 4.8 Deployment jobs and Environments
The cloud Promote stage and the on-prem Deploy stage use `deployment:` jobs rather than `job:`. A
deployment job targets an **Environment**, which brings:
- **Approvals and checks** (e.g. a manager approves prod, only during business hours),
- **Deployment history** per environment,
- for on-prem: **VM resources**, so the job runs *on the IIS server itself* through an outbound agent, with no inbound ports or WinRM.

### 4.9 Safe on-prem deployment
The IIS script is **idempotent**: running it twice gives the same result. Its steps:
1. Validate the artifact: not empty, not ZIP-only, and for .NET Core `web.config` must be at the root.
2. Create the folder, app pool and IIS application if they're missing, otherwise align their settings. It sets `v4.0` for .NET Framework and "No Managed Code" for .NET Core and static sites.
3. **Back up** the current release to a timestamped folder and keep the last N.
4. Stop the pool, `robocopy /MIR`, then start the pool again in a `finally` block so it always restarts.
   robocopy exit codes 0–7 mean success, so `LASTEXITCODE` is reset.
5. **Health check** (up to 10 tries). If it fails, **restore the backup** and fail the run.

## 5. File-by-file walkthrough

### `templates/ci-cloud-workflow.yml`
| Section | What to say |
|---|---|
| `parameters` | About 50 typed parameters with defaults and `values:` lists. Destinations are two **objects** (`sandbox`, `prod`) that hold the service connections, cluster, Key Vault and APIM names. |
| `variables` | A compile-time `${{ if containsValue(parameters.prodBranches, …) }} / ${{ else }}` block resolves the destination **once**; everything downstream reads `$(aksNamespace)` etc. |
| `Validate` stage | PR only. Build, tests, Sonar and gated source scan. If the PR targets a protected branch: candidate image `pr-<n>-<sha>`, gated image scan, push, optional sign, email notice. |
| `Build` stage | Same build, then `docker build` with OCI labels (commit and repo), gated image scan, push, digest exported as an **output variable**, then sign by digest. |
| `PrepareCluster` | `az aks get-credentials`, `kubelogin` for Entra-enabled clusters, then a namespace check and an **RBAC pre-flight** (`kubectl auth can-i`). Applies a ConfigMap generated from the `appConfig` object through `${{ each }}` (the `CFG_*` env-var trick). |
| `Promote` | Deployment job on `aks-prod`/`aks-sandbox`. Checks out the GitOps repo, rewrites the image line with `sed` (works whether the line has a tag or an older digest), commits, then pushes with rebase-and-retry. |
| `VerifyRollout` | Polls until the Deployment's image contains the new digest (proving Argo CD synced), then runs `kubectl rollout status`. |
| `SyncApim` | Optional. Gets the internal LB IP, downloads the live OpenAPI JSON, validates it parses, then `az apim api import`. |

### `templates/ci-onprem-workflow.yml`
| Section | What to say |
|---|---|
| Agent selection | `${{ if }} / ${{ elseif }} / ${{ else }}` in `pool`: a self-hosted override, Windows for .NET Framework, otherwise Linux. |
| Parallel scan job | Trivy only runs on Linux, so it runs as a separate job alongside the (possibly Windows) build. |
| `environments` object | A list of `{name, branches, environment, vmTags, iis…}`. It replaced a chain of nested `iif()` calls. Adding an environment is a data change, not a logic change. |
| Deploy stage | Generated by `${{ each }}` + `containsValue`, so only the matching stage exists. Values reach PowerShell through `env:`, not string interpolation, which avoids quoting bugs and injection. |

### `templates/steps/*`
| File | Highlights |
|---|---|
| `build-and-analyze.yml` | One switch for java/dotnet/frontend, wrapped in Sonar prepare/analyse. Both orchestrators and both PR and branch builds use it, so there's no duplicated build logic. |
| `java-build.yml` | `JavaToolInstaller` → optional `MavenAuthenticate` → `Cache@2` for `~/.m2` → `Maven@4` with JUnit + JaCoCo. Tests can be skipped by parameter. |
| `dotnet-build.yml` | Core: `UseDotNet`, restore, build, test with coverage, then publish with `modifyOutputPath: false` (files at the root). Framework: NuGet + `VSBuild` file-system publish + `VSTest`. |
| `frontend-build.yml` | `UseNode`, npm cache, `npm ci`, `lint`/`test:ci` (skipped if absent), `build`. |
| `security-scan.yml` | Four phases in one file; the Trivy install comes from the **signed apt repo** (not `curl | sh`). |
| `image-sign.yml` | Downloads cosign and **checks its SHA-256** against the release checksums before running it, requires a digest-pinned ref, then signs, attests and verifies. |
| `pr-notify.yml` | Python `smtplib` with STARTTLS. Credentials come from **secret variables by name**. Mail failures are warnings, never build failures. It's the fallback to a Service Hook. |

### `tests/validate_templates.py`: testing YAML that has no test runner
Azure DevOps has no local runner for templates, so I wrote a static validator:
- a custom YAML loader that **rejects duplicate keys** (PyYAML silently keeps the last one),
- every `${{ parameters.X }}` must be **declared**,
- every `template:` path must **exist** (including `file@repo` references),
- every call must pass only **known** parameters, include all **required** ones, and use allowed **values** and correct **types**.

It also **extracts every inline script** so CI can run ShellCheck and PSScriptAnalyzer on Bash and
PowerShell that is embedded in YAML. **15 unit tests** prove that each check catches the mistake it targets.
For full confidence there's an optional workflow that calls the **Azure DevOps Pipelines preview API**
(`previewRun: true` + `yamlOverride`). Azure DevOps compiles the examples against the PR branch
server-side, without running anything.

## 6. Walk-through: what happens when…

**…a developer opens a PR into `main` on `orders-api`?**
1. Validate stage: Maven build + tests + JaCoCo, Sonar quality gate, Trivy source scan (gated).
2. Then CandidateImage: `docker build`, Trivy image scan (gated), push `pr-42-1a2b3c4d`, cosign sign and verify, then an email to the review mailbox with the PR and run links.
3. Nothing is deployed. The branch policy requires this run to pass before merge.

**…the PR is merged?**
1. Build stage on `main` resolves to **prod**. It builds, scans (gated), pushes `orders-api:<runId>`, gets the digest and signs it.
2. PrepareCluster: RBAC pre-flight in `orders-prod`, then applies the ConfigMap.
3. Promote: **waits for approval** on the `aks-prod` environment, then commits the digest to `apps/orders-api/prod/deployment.yaml`.
4. Argo CD syncs. VerifyRollout confirms the digest is live and the rollout is healthy.
5. SyncApim imports the new OpenAPI spec into the prod APIM instance.

**…someone pushes to `uat` on a .NET Framework app?**
Build on a Windows agent and Trivy on Linux run in parallel. Only `Deploy_uat` is generated. The deployment
job runs on servers tagged `iis-uat`: back up, mirror, health check, and restore if unhealthy.

## 7. Likely interview questions and strong answers

**Q: Why templates instead of copying a good pipeline?**
A: One fix or upgrade reaches every service. Security steps can't be skipped because of `extends`. Versioned tags give teams a controlled upgrade path.

**Q: How do you stop a template change from breaking 50 pipelines?**
A: Semantic versioning, with consumers pinned to tags. CI on the template repo runs static validation, script linting and, optionally, Azure DevOps server-side compilation of real example pipelines. Breaking changes get a new major version and a changelog entry.

**Q: Explain `${{ }}` vs `$( )` vs `$[ ]`.**
A: Compile-time template expressions; runtime macros substituted before a task runs; runtime expressions evaluated when a job or stage starts. (Give the branch → destination and stage-output digest examples.)

**Q: How does the digest get from the Build stage to the Promote stage?**
A: The push step writes `##vso[task.setvariable variable=IMAGE_DIGEST;isOutput=true]`. The later stage maps it with `$[ stageDependencies.Build.BuildScanSignPush.outputs['PushImage.IMAGE_DIGEST'] ]`.

**Q: Why GitOps? Isn't `kubectl apply` simpler?**
A: It's simpler on day one. GitOps gives an audit trail, `git revert` rollbacks and drift correction, and CI doesn't need cluster-admin rights. I handle the main downside, not knowing when the deploy has actually happened, with the VerifyRollout stage.

**Q: How do you handle vulnerabilities without blocking everyone?**
A: Separate report and gate. Everything is visible; only fixable criticals block, and only on PRs and protected branches. Exceptions are documented in `.trivyignore` with an expiry date.

**Q: Where are the secrets?**
A: No secret appears in YAML. Azure access uses service connections (preferably workload identity federation). The signing key stays in Key Vault. SMTP credentials are secret variables referenced by name. App secrets belong in Key Vault through the Secrets Store CSI driver, not in the ConfigMap.

**Q: How does the on-prem deploy reach a server behind a firewall?**
A: An Environment VM resource: an agent on the server polls Azure DevOps over outbound HTTPS. No inbound ports, no WinRM, no stored server credentials.

**Q: What happens if a deploy breaks the app?**
A: On-prem: the health check fails, the script restores the timestamped backup, then fails the run. Cloud: the rollout status fails the run; rollback is a revert in the GitOps repo, or Argo CD's rollback.

**Q: What would you improve?**
A: Admission control for signatures (Kyverno/Ratify), SBOM attestations, cosign 3, Argo Rollouts canaries, IIS blue/green, and workload identity federation everywhere.

## 8. How to describe it honestly

- This is a **personal portfolio project** that shows patterns common in enterprise platform teams. It is written from scratch, with no employer code, names or infrastructure.
- What is **proven in CI**: YAML validity, template wiring (parameters, references, types), Bash and PowerShell static analysis.
- What **needs a real Azure DevOps organisation and Azure resources** to run end-to-end: the pipelines themselves. Be ready to say exactly which parts you've run and which you've designed and statically validated. Interviewers respect that precision.

## 9. Numbers to quote

| Item | Value |
|---|---|
| Orchestrator templates | 2 (cloud, on-prem) |
| Step templates | 7 |
| Supported stacks | Java (Maven), .NET Core, .NET Framework, React/Vite, Angular, container-only |
| Validator unit tests | 15 |
| Inline scripts linted in CI | 24 (23 Bash, 1 PowerShell) |
| Lines in a consuming pipeline | ~25 minimum; 75–105 in the full examples (mostly parameters) |
