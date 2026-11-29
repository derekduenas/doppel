# PM US v2 Shadow admission

Keep this draft held until H4. The frozen v1 evaluator and scoring hash are unchanged. The v1 admission entry still rejects adapted genomes.

## Post-H4 operator sequence

1. Pin evaluator v2 and register the selected family and time range. Freeze the operator-signed PM US executable and probability model before any holdout tape access. Use the v2 replay exporter with its operator-managed replay journal. The exporter claims the trial before reading tape, writes the canonical candidate replay and `probability-observations.json`, and records the claim digest in the binding result.
2. Run family promotion against the closed trial ledger. Use `doppel promote bundle --evaluator-v2 ...` to produce the operator-signed approval and the exact genome, probability model, replay and gate evidence.
3. Finalize the one-shot validation using the exported panel. This command reads no tape:

   ```sh
   doppel promote holdout --freeze "$FREEZE" --registry-root "$REGISTRY" \
       --journal "$HOLDOUT_JOURNAL" --bundle "$SIGNED_BUNDLE" --candidate "$CANDIDATE" \
       --replay-claim "$REPLAY_CLAIM" --signing-key "$SIGNING_KEY" \
       --public-key-hex "$PUBLIC_KEY_HEX" --commit-sha "$COMMIT_SHA" \
       --plan-sha256 "$PLAN_SHA256" --family "$FAMILY" --trial-id "$TRIAL_ID"
   ```

   Supply the same active roster as the bundle using repeated `--active-genome` values. The claim is the exporter's `<genome_id>/replay.started.json`. A claimed validation, including a failed or interrupted attempt, cannot be repeated in the operator's holdout journal. The signed `holdout.json` and `holdout.sig` are published to the existing bundle without replacing previous results. The receipt binds the approval, installed evaluator, executable, scorer, replay claim, sealed data, trial closure, observation panel, and exact watchdog policy. A gate pass requires strict positive lower CI on the signed window grid.
4. The paper runtime selects v2 only from root-owned `doppel-shadow-operator/2` approval with the existing scope fields plus `evaluator_code_sha256` set to the reviewed installed evaluator v2 hash. Admission re-verifies the shared statistical gates and the signed holdout before issuing the local active receipt. The paper journal pins the holdout and watchdog-policy hashes. The adapted paper simulator shares the replay's tick, lot, latency, L2 and realized fee logic. Open exposure remains counted until the first resolving receipt, and the monitor uses the preregistered 95-of-100 coverage rule.

The legacy operator schema and v1 admission route retain their original behavior for unadapted genomes. No activation, hardware access, or real tape verification was performed for this draft.
