# QC report image

This image bundles everything `Mad4HatterQcReport.wdl` needs: R, the Quarto CLI,
and `ampseqQC` installed from `EPPIcenter/ampseq-qc` ref `terra-prototype`
(`ampseqQC::render_qc_report()` is the existing report function), plus Python
and `pyops-service-toolkit` for `write_metrics_to_sample_table.py`.

GitHub Actions publishes it on push to `terra-prototype`. The tag is
`ghcr.io/eppicenter/mad4hatter-wdl:terra-prototype`. It is not tagged `latest`,
and pushes to `main` do not publish it. The workflow is
`.github/workflows/docker-prototype.yml`. The build context is the repo root,
because the Dockerfile copies `bin/write_metrics_to_sample_table.py`.

Terra pulls the image with no credentials, so the package has to be public.
After the first push, set the package visibility to public and link it to this
repository. A private package fails when Cromwell tries to pull it.

## Local build

Run from the repo root. Terra workers are `linux/amd64`. On an Apple Silicon
Mac, pass `--platform linux/amd64`.

```bash
docker buildx build \
  --platform linux/amd64 \
  -f docker/qc_report/Dockerfile \
  -t ghcr.io/eppicenter/mad4hatter-wdl:terra-prototype \
  --load \
  .
```

The workflow default is this tag. Both `generate_qc_report` and
`write_metrics_to_workspace_table` use it.
