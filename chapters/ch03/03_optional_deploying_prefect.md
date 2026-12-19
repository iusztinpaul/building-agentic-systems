# Deploying Prefect

> **Optional:** You can go through the whole book only by running locally, so deploying the full system to the cloud is optional. To skip it, continue with [Chapter 4](../ch04/README.md).

The guide for deploying the pipelines to Prefect Cloud, from Chapter 3, section `3.3 Deploying the pipelines to Prefect Cloud` of the book. It assumes the MongoDB Atlas cluster from [Deploying MongoDB](02_optional_deploying_mongodb.md) is up and `make env-status` prints `prod`.

## Serving the Prefect deployments

[`orchestrator.py`](../../apps/memory/src/tree/orchestrator.py) registers these deployments:

| Deployment | Role | Group |
| :-- | :-- | :-- |
| `data-etl-worker` | Ingests one shard of sources | `data` |
| `memory-extract-etl-worker` | Turns one shard of documents into memory | `memory` |
| `online-pipeline` | Takes one source through data and memory | both |
| `offline-pipeline` | Takes a batch of sources through data and memory. Scheduled at 3 AM UTC, but paused | both |

Locally, the `prefect-worker` container from `make local-start` serves them all. While the local stack is running, you can see them at http://127.0.0.1:4200/dashboard:

![Figure 3.5 The deployments in Prefect's dashboard. Note the offline-pipeline scheduled every day at 03:00 AM UTC](assets/3_3_1_prefect_deployments.png)

The local worker runs at most 6 flow runs at a time. To change it, set `concurrency.runner_global_limit` in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml) and [rebuild the worker](../../setup/02_the_local_stack.md#rebuilding-the-worker).

## Prefect Cloud: the pipelines, hosted

### 1. Create the credentials

1. Create an account and a [workspace](https://docs.prefect.io/v3/manage/cloud/workspaces) on [Prefect Cloud](https://app.prefect.cloud). Its free tier is enough.
2. Create an [API key](https://docs.prefect.io/v3/how-to-guides/cloud/manage-api-keys) named `tree-prefect`.

    ![Creating the `tree-prefect` API key in Prefect Cloud (user menu → **API Keys**)](assets/3_3_1_prefect_api_key.png)

3. Create a GitHub [fine-grained personal access token](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens) named `tree-github-pat`, with **Public repositories (read-only)** access. If your fork is private, select it and give the token **Contents: Read-only** instead.

    ![The fine-grained `tree-github-pat` token with public read-only access](assets/3_3_1_github_pat.png)

### 2. Check your fork

Prefect Cloud runs the code from the `main` branch of your GitHub fork, not the one on your machine:

```bash
git remote get-url origin
```

Expected output:

```text
https://github.com/<your-username>/building-agentic-systems.git
```

If it prints the book's repository instead, run `gh repo fork --remote`, which makes your fork the `origin`.

### 3. Fill in `.env.prod`

The setup script copies these values to Prefect Cloud, so all of them must be the production ones:

| Variable | Value |
| --- | --- |
| `PREFECT_API_URL` | `https://api.prefect.cloud/api/accounts/<account-id>/workspaces/<workspace-id>` |
| `PREFECT_API_KEY` | The Prefect API key, `pnu_...` |
| `GITHUB_PAT` | The GitHub token |
| `MONGO_*` | Already set in [Deploying MongoDB](02_optional_deploying_mongodb.md) |
| `BRIGHTDATA_API_KEY`, `BRIGHTDATA_UNLOCKER_ZONE`, `BRIGHTDATA_SERP_ZONE` | Same as in `.env` |
| `GOOGLE_API_KEY`, `VOYAGE_API_KEY` | Not used by the data pipelines. You add the Voyage key in Chapter 5 |
| `OPIK_API_KEY`, `OPIK_WORKSPACE`, `OPIK_PROJECT_NAME` | Optional, for observability |

### 4. Deploy the data pipelines

Create your user in the production database, as it's separate from the local one. **Replace `your-email@example.com`** with the email you will sign in with on FastMCP Gateway in Chapter 5, as the deployed MCP server finds you by it:

```bash
make memory-signup USER_IDENTIFIER=your-email@example.com
```

Expected output, where `Created user ...` shows up only the first time:

```text
Created user identifier=<your-email> id=<user-id>
Set current user -> id=<user-id>
```

Deploy, which takes about 2 minutes:

```bash
make memory-deploy-prefect-setup-up GROUPS=data
```

Expected output:

```text
Saved Secret block tree-github-pat (GitHub PAT)
Seeded 14 runtime config store(s).
Created prefect:managed work pool 'tree-managed'.
Upserted limit 'embedding-requests' (2000 RPM).
Deploying the code of https://github.com/<your-username>/building-agentic-systems.git @ main
Deployed data-etl-worker to tree-managed
Deployed online-pipeline to tree-managed
Deployed offline-pipeline to tree-managed
Deployed 3 pipeline(s) to tree-managed.
```

An `Env <VAR> is empty` warning means that the pipelines run without that variable. Set it and run the command again, as it's safe to repeat.

Check the deployments:

```bash
make memory-deploy-prefect-setup-status
```

Expected output:

```text
work pool: tree-managed type=prefect:managed status=WorkPoolStatus.READY
limit: embedding-requests limit=2000 decay=33.333333333333336/s active=True
  data-etl-worker/data-etl-worker: work_pool=tree-managed ref=branch:main
  online-pipeline/online-pipeline: work_pool=tree-managed ref=branch:main
  offline-pipeline/offline-pipeline: work_pool=tree-managed ref=branch:main
```

You should see the same deployments in Prefect Cloud:

![The `data-etl-worker`, `offline-pipeline`, and `online-pipeline` deployments in Prefect Cloud after `setup-up GROUPS=data`](assets/3_3_1_prefect_cloud.png)

After you change the deployments, such as their schedule, push to `main` and apply the change. It ends with `Updated 3 pipeline(s) on tree-managed.`:

```bash
make memory-deploy-prefect-setup-update GROUPS=data
```

To run another branch than `main`, or one commit (its full SHA), pin the deployments to it. The status command then prints the new `ref`:

```bash
make memory-deploy-prefect GROUPS=data GIT_REF=<branch-or-commit>
```

<details>
<summary><strong>Prefect Cloud gotchas</strong></summary>

**The free tier allows one work pool per workspace.** If the workspace already has one from another project, delete it or use a new workspace.

**The free tier allows 5 deployments.** We use 4, plus a fifth one in the `graphrag` mode from Chapter 9, so there is no room for other projects' deployments.

**Never run `make memory-serve-workflows` on `make env-prod`.** It overwrites the cloud deployments, which then show up as `work_pool=<none — clobbered, re-run up>` in the status. Run `make memory-deploy-prefect-setup-up` to restore them.

**Treat a failed CD run as a production incident.** When our Prefect Cloud API key expired, every CD run failed with `401` for hours, the deployments silently stayed pinned to the old commit, and the new `offline-pipeline` deployment was never registered. Service accounts, Prefect's non-expiring keys for CI, start at the Team plan, so on Hobby or Starter, give the API key a long expiration and set a reminder before it lapses.

</details>

## Running the backfill in the cloud

On `make env-prod`, the commands you used locally run on Prefect Cloud. The backfill takes about 6 minutes:

```bash
make memory-run-data-pipeline SOURCE_FILE="sources/backfill.yaml"
```

Expected output, at the end of the logs:

```text
Done. Flow completed successfully.
```

![The backfill in Prefect Cloud: one `offline-pipeline` run hosts the `data-etl-coordinator` subflow, which dispatches five `data-etl-worker` runs (`shards=5 succeeded=5`)](assets/3_3_1_prefect_backfill.png)

Check that the documents landed in Atlas:

```bash
make memory-check-db
```

Expected output, among the other collections:

```text
Checking MongoDB connectivity: mongodb+srv://tree.bxu1mim.mongodb.net (user=tree)
Ping OK.
Databases: tree, admin, local
  tree.documents: 10226 docs
  tree.users: 1 docs
```

## Continuous deployment

On every push to `main`, after CI passes, [cd.yml](../../.github/workflows/cd.yml) updates the deployments and pins them to that commit. To turn it on, enable the workflows from your fork's **Actions** tab, as GitHub disables them on new forks. Then, point `gh` to your fork:

```bash
gh repo set-default <your-username>/building-agentic-systems
```

Add the Prefect Cloud credentials as repository secrets. Each command asks for the value and confirms that the secret is set:

```bash
gh secret set PREFECT_API_URL
```

```bash
gh secret set PREFECT_API_KEY
```

Without both secrets, CD passes but skips the deployment, with the notice `Skipped: no PREFECT_API_URL / PREFECT_API_KEY repository secrets.`, so a fork that deploys nothing stays green. Setting only one of them makes CD fail.

Expected outcome: after the next push to `main`, the **CD** workflow passes, and `make memory-deploy-prefect-setup-status` prints `ref=commit:<sha>` instead of `ref=branch:main`.

To run the same update by hand, use the command below on `make env-prod`. It deploys the code from `main`:

```bash
make memory-deploy-prefect
```

Expected output, at the end: `Applied 4 Prefect deployment(s) on tree-managed @ main: ...`.

## Teardown

Delete the data deployments from Prefect Cloud. Without `GROUPS`, it deletes every deployment and the work pool. Your data stays in Atlas. It asks you to confirm, then prints `Tore down the data deployments.`:

```bash
make memory-deploy-prefect-setup-down GROUPS=data
```

The credentials also stay in Prefect Cloud. Delete the `tree-*` blocks and variables from its dashboard.

## Next steps

To learn the agent design patterns, continue with [Chapter 4](../ch04/README.md).
