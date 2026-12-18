# Example GitOps repository layout

This folder shows what the separate **GitOps repo** (the one Argo CD watches) looks like.
In real life it is its own repository; it is included here so the whole flow is visible in one place.

```
apps/
  orders-api/
    prod/deployment.yaml            <- main/master/prod builds write here
    sandbox/dev/deployment.yaml     <- the dev branch writes here
    sandbox/uat/deployment.yaml     <- the uat branch writes here (one folder per branch)
argocd/
  applicationset.yaml               <- one Argo CD Application per folder
```

The pipeline never runs `kubectl apply`. It only commits a new **image digest** to the right
`deployment.yaml`; Argo CD notices the commit and syncs the cluster. Git history is therefore the
deployment history, and rolling back is a `git revert`.
