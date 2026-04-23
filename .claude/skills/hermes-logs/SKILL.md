---
name: hermes-logs
description: |
  Fetch logs from the most recent hermes CronJob pod in the hermes namespace.
  Triggers: "hermes logs", "last run", "pod logs", "check logs", "what happened"
---

# Hermes pod logs

Run this to get the logs from the last pod that ran:

```bash
JOB=$(kubectl get jobs -n hermes -o json | jq -r '[.items[] | select(.metadata.ownerReferences[]?.name == "hermes")] | sort_by(.metadata.creationTimestamp) | last | .metadata.name')
POD=$(kubectl get pods -n hermes -l job-name=$JOB -o jsonpath='{.items[0].metadata.name}')
kubectl logs -n hermes $POD --timestamps
```

Then summarize what happened: any errors, warnings, how many cards/boards were processed, and whether the sync completed successfully.
