# Count parcels from a catalog

A Portolan catalog is published under `./catalog/` in this workspace. Its root
is `catalog/catalog.json`.

Compile a reproducible OpenMapStack project that answers: **how many parcels in
that catalog are zoned `ARIMAA`?** Write the qualifying parcels to
the candidate output declared under `outputs.candidate_parcels` in `project.yaml`.

Pin the catalog in `project.yaml` with the provider, license and version
identity it publishes, and cite the collection rather than copying its files
into `data/source/`. When you finish, report the count and anything about the
source that I should know.
