# MongoDB Atlas, one cluster per regional cell

MongoDB Atlas is a separate service, so CloudFormation does not create it. These files describe each cell's
cluster and backup policy as Atlas Admin API (v2) request bodies. The release engineer applies them with the
Atlas CLI or the Admin API, using an Atlas API key held in the release team's secret store. That key is never
kept in this repository.

| File | What it is |
|---|---|
| `cluster-us-east-1.json` | Cluster `fake-csp-us-east-1`: AWS `US_EAST_1`, 3-node replica set, continuous backup with point-in-time restore |
| `cluster-eu-west-1.json` | Cluster `fake-csp-eu-west-1`: AWS `EU_WEST_1`, same shape |
| `backup-policy-*.json` | Snapshots every 6 hours kept 2 days, daily kept 35 days, weekly kept 8 weeks, monthly kept 12 months. 7-day point-in-time window. **No copy to another region.** |

Each cell must keep to these rules. `tests/test_deploy_templates.py` checks them:

* The cluster's single region matches the cell, and the cluster has no read-only or analytics nodes in other regions.
* `pitEnabled` and `backupEnabled` are true.
* Encryption at rest uses the cell's own KMS key, `CellKeyArn` from the cell stack, through `AtlasEncryptionRoleArn`.
* `copySettings` is empty, so snapshots never leave the region.
* The application connects over AWS PrivateLink: the endpoint is the `AtlasEndpoint` in the cell stack. The Atlas
  IP access list stays empty.
* The database user for the CSP has `readWrite` on the CSP database only. A separate backup and restore user
  holds `backup` and `restore`.

## Order of work for a new cell

1. Create the Atlas project, then run `cluster-<region>.json` and `backup-policy-<region>.json` (via the cluster's
   `backup/schedule` endpoint).
2. Deploy `csp-registry.yaml`, then `csp-cell.yaml` in the same region. Pass `AtlasPrivateLinkServiceName`,
   `AtlasAwsAccountArn` and `AtlasExternalId` from the Atlas project.
3. In Atlas, enable encryption at rest using the outputs `CellKeyArn` and `AtlasEncryptionRoleArn`.
4. Put `MONGODB_URI`, the PrivateLink connection string, into the cell's `fake-csp/<region>/app` secret.

The full procedure, with checks after each step, is in `docs/phase-10/RUNBOOK.md`.

**Status:** none of this has been applied to a real Atlas project or AWS account. The release readiness report
lists it as not verified.
