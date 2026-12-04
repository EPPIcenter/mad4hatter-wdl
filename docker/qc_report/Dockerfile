FROM rocker/tidyverse:4.4.2

# R packages imported by ampseqQC, beyond what tidyverse already provides.
# Quarto is still required: ampseqQC::render_qc_report() calls the Quarto CLI.
RUN R -e "install.packages(c('ggbeeswarm', 'kableExtra', 'plotly', 'remotes'), repos = 'https://cloud.r-project.org')"

ARG QUARTO_VERSION=1.6.39
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && curl -LO https://github.com/quarto-dev/quarto-cli/releases/download/v${QUARTO_VERSION}/quarto-${QUARTO_VERSION}-linux-amd64.deb \
    && apt-get install -y ./quarto-${QUARTO_VERSION}-linux-amd64.deb \
    && rm quarto-${QUARTO_VERSION}-linux-amd64.deb \
    && rm -rf /var/lib/apt/lists/*

# Python + pyops-service-toolkit, used by write_metrics_to_sample_table.py to
# upsert QC status onto the Terra workspace tables.
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pip git \
    && rm -rf /var/lib/apt/lists/*
ARG PYOPS_SERVICE_TOOLKIT_VERSION=12.19.0
RUN pip3 install --no-cache-dir --break-system-packages --ignore-installed \
        "git+https://github.com/broadinstitute/pyops-service-toolkit.git@v${PYOPS_SERVICE_TOOLKIT_VERSION}#egg=pyops-service-toolkit"

# Prototype package. render_qc_report() is the existing function; the ref is
# what makes this image see the terra-prototype branch of ampseq-qc. The image
# cannot be built until that branch exists on GitHub.
ARG AMPSEQ_QC_REF=terra-prototype
RUN R -e "remotes::install_github('EPPIcenter/ampseq-qc', ref='${AMPSEQ_QC_REF}', upgrade='never')"

RUN mkdir -p /opt/mad4hatter/bin
COPY bin/write_metrics_to_sample_table.py /opt/mad4hatter/bin/write_metrics_to_sample_table.py
