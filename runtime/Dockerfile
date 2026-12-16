# Verified Docker Hub manifest; no tag resolution at build time.
FROM pytorch/pytorch@sha256:77f17f843507062875ce8be2a6f76aa6aa3df7f9ef1e31d9d7432f4b0f563dee AS dependencies
ENV PIP_NO_CACHE_DIR=1 HF_HUB_DISABLE_XET=1 PYTHONDONTWRITEBYTECODE=1 \
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
WORKDIR /opt/actvoice
# Version verified against Launchpad's published jammy/amd64 metadata.
RUN apt-get update && apt-get install -y --no-install-recommends \
    'sox=14.4.2+git20190427-2+deb11u2ubuntu0.22.04.1' \
    && dpkg-query -W sox libsox3 libsox-fmt-base \
    && rm -rf /var/lib/apt/lists/*
COPY runtime/requirements.lock /opt/runtime-requirements.lock
RUN python --version && command -v openssl && openssl version \
    && python -m pip install --require-hashes -r /opt/runtime-requirements.lock \
    && python -m pip check \
    && python -m pip freeze > /opt/runtime-installed.txt \
    && rm -rf /root/.cache

FROM dependencies AS bundle
COPY app/__init__.py app/nosana_contract.py app/nosana_qwen.py app/nosana_runtime.py ./app/
COPY runtime/build_bundle.py ./runtime/build_bundle.py
RUN python -m runtime.build_bundle && rm -rf /root/.cache

FROM dependencies AS runtime
ARG SOURCE_COMMIT
LABEL org.opencontainers.image.source="https://github.com/web3blind/actvoice" \
    org.opencontainers.image.revision="$SOURCE_COMMIT" \
    org.opencontainers.image.licenses="Apache-2.0" \
    actvoice.model.revision="85e237c12c027371202489a0ec509ded67b5e4b5" \
    actvoice.tokenizer.revision="7dd38ad4e9bad454aae9cd937d0cd577604fe229"
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
    ACTVOICE_QWEN_BUNDLE=/opt/qwen-bundle
COPY --from=bundle /opt/qwen-bundle /opt/qwen-bundle
COPY app/__init__.py app/nosana_contract.py app/nosana_qwen.py app/nosana_runtime.py app/nosana_entrypoint.py app/nosana_worker.py app/nosana_bootstrap.py ./app/
COPY runtime/characterize.py ./runtime/characterize.py
RUN useradd --uid 10001 --create-home actvoice
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["python", "-m", "app.nosana_entrypoint"]
