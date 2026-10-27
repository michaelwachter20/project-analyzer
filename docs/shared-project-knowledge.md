# Shared project knowledge (replaced)

The suite's contract is now [suite-knowledge.md](suite-knowledge.md): one project database per job
(`<shared>\projects\<slug>.db`, layout in [`schema/project-db.sql`](../schema/project-db.sql)), good practices in
`<shared>\practices.json`, and each tool's software know-how kept separately.

The per-job JSON notes files described here before (`<shared>\projects\<slug>.json`) are imported into the job's
database the first time a tool opens it, and renamed `<slug>.json.imported` (see "Moving from the JSON notes files"
in the new contract).
