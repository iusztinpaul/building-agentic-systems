# Deploying MongoDB

> **Optional:** The whole book also runs locally. To skip the cloud deployment, continue with [Chapter 4](../ch04/README.md).

This guide follows section `3.2 Deploying the database to MongoDB Atlas` of the book.

## Managing environment variables

Each environment has its own file: `.env` for local and `.env.prod` for production. Every `make` command loads the file of the active environment. If you installed [direnv](../../setup/03_optional_tools.md#direnv-for-the-mcp-clients-and-the-cloud), every shell loads it too.

Create the production file. The command never overwrites an existing one:

```bash
cp -n .env.example .env.prod
```

Switch to production. Use `make env-local` to switch back:

```bash
make env-prod
```

Print the active environment:

```bash
make env-status
```

Expected output:

```text
Env target: prod (.env.prod)
```

If it prints `local`, the commands below run against your local Docker stack.

## MongoDB Atlas: the warehouse, managed

### 1. Create the credentials

Create an account on [MongoDB](https://www.mongodb.com/). The free M0 tier, with 512 MB of storage, is enough. Then, in the Atlas console:

1. [Create a project](https://www.mongodb.com/docs/atlas/tutorial/manage-projects/) named `Tree`. The deployment script finds it by this name.

    ![Creating the `Tree` project](assets/3_2_3_atlas_project.png)

2. [Create a service account](https://www.mongodb.com/docs/atlas/api/service-accounts-overview/) named `tree-atlas`, from Organization → **Identity & Access** → **Applications** → **Add new** → **Service Account**. Copy the client ID and the secret. Atlas shows the secret only once.

    ![Creating the `tree-atlas` service account](assets/3_2_3_atlas_service_account.png)

3. Give it access to the project, from Project → **Project Identity & Access** → **Invite to Project**. Search for it by its client ID, not its name. Select **Project Owner**, or only the three roles the script uses: **Cluster Manager**, **Database Access Admin**, and **Network Access Manager**. Without this access, the script fails with `401 NOT_IN_GROUP`.

    ![Granting `tree-atlas` Project Owner from the project's Invite to Project dialog](assets/3_2_3_atlas_service_account_project_owner.png)

4. [Add your IP](https://www.mongodb.com/docs/atlas/security/ip-access-list/) to the **service account's API access list**. Without it, the script fails with `403 IP_ADDRESS_NOT_ON_ACCESS_LIST`. Use the IP that this command prints, as the one the console detects can differ behind a VPN:

    ```bash
    curl -s https://checkip.amazonaws.com
    ```

    ![Adding your terminal's IP to the service account's API access list](assets/3_2_3_atlas_api_access_list.png)

### 2. Fill in `.env.prod`

Generate a password for the database user:

```bash
make generate-password
```

Set these variables:

| Variable | Value |
| --- | --- |
| `MDB_MCP_API_CLIENT_ID` | The service account's client ID |
| `MDB_MCP_API_CLIENT_SECRET` | The service account's secret |
| `MONGO_INITDB_ROOT_USERNAME` | The database user to create |
| `MONGO_INITDB_ROOT_PASSWORD` | The password you generated |
| `MONGO_SCHEME` | `mongodb+srv` |
| `MONGO_HOST` | Empty until you create the cluster |
| `MONGO_CONNECTION_STRING` | Comment out the local line and uncomment the `mongodb+srv` one below it |

### 3. Create the cluster

Create the M0 cluster and the database user, and open the network to any IP, `0.0.0.0/0`:

```bash
make memory-atlas-up
```

Expected output, where the last line is your cluster's address:

```text
Creating cluster tree (Free/GCP/WESTERN_EUROPE)...
Cluster tree state=CREATING
Cluster tree state=IDLE
mongodb+srv://tree.bxu1mim.mongodb.net
```

Copy the address to `.env.prod`, without the `mongodb+srv://` prefix:

```bash
MONGO_HOST=tree.bxu1mim.mongodb.net
```

The Atlas console shows the cluster:

![The `tree` cluster in the Atlas console](assets/3_2_3_atlas_cluster.png)

To see the project's IP access list, open the `Tree` project → **Security** → **Database & Network Access** → **IP Access List**:

![The project IP access list after `atlas-up`: a single `0.0.0.0/0` entry](assets/3_2_3_atlas_ip_access_list.png)

> **Tradeoff:** We open the cluster to any IP, as FastMCP Gateway, from Chapter 5, has no static IPs on its free plan, and yours changes with every network. Only the database password and TLS protect the cluster, so keep the password long and never commit `.env.prod`. For a tighter setup without FastMCP Gateway, replace `0.0.0.0/0` in the project's IP access list with the [six static IPs of Prefect Managed](https://docs.prefect.io/v3/how-to-guides/deployment_infra/managed) plus your own.

### 4. Check the cluster

Print its state and address:

```bash
make memory-atlas-status
```

Expected outcome: a `state=IDLE` line, followed by the address. `CREATING` means Atlas is still working.

Connect to it with your credentials:

```bash
make memory-check-db
```

Expected output:

```text
Checking MongoDB connectivity: mongodb+srv://tree.bxu1mim.mongodb.net (user=tree)
Ping OK.
```

If the `Databases:` line contains `sample_mflix`, drop it from the Atlas console (**Data Explorer** → `sample_mflix` → **Drop Database**). This sample dataset takes a quarter of the free storage, and the full backfill doesn't fit next to it. For the same reason, skip the console's **Load sample dataset** banner.

To look at the data, use **Browse Collections** in the Atlas console:

![The `tree` database in the Atlas Data Explorer, here after the backfill from Deploying Prefect](assets/3_2_3_atlas_data_explorer.png)

### Customizing the cluster

Pass other specifications through `ATLAS_ARGS`. For example, create a paid staging cluster:

```bash
make memory-atlas-up ATLAS_ARGS="--cluster tree-staging --tier M10 --provider AWS --region US_EAST_1"
```

To change an existing cluster, pass the same arguments to `make memory-atlas-update`.

For any other operation, such as `atlas clusters list`, use the official [MongoDB Atlas CLI](https://www.mongodb.com/docs/atlas/cli/current/). It has its own login, `atlas auth login`.

<details>
<summary><strong>MongoDB Atlas gotchas</strong></summary>

**The script skips the database user without a warning** if `MONGO_INITDB_ROOT_USERNAME` or `MONGO_INITDB_ROOT_PASSWORD` is empty. `make memory-check-db` then fails to authenticate.

**Changing the password doesn't update Atlas.** An existing user keeps the old password when you re-run `make memory-atlas-up`. Change it in the Atlas console first, then in `.env.prod`.

**Don't run the tests against Atlas.** They fail with *"The maximum number of FTS indexes has been reached for this instance size"*. Run them on `make env-local`.

</details>

## Teardown

**Permanently delete the cluster and all its data.** The command asks you to confirm, then prints `Delete requested for tree.`:

```bash
make memory-atlas-down
```

## Next steps

To deploy the pipelines, continue with [Deploying Prefect](03_optional_deploying_prefect.md).
