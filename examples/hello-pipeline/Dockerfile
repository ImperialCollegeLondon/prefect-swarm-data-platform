# The example app's image: its flows on the platform's Prefect image. The same image runs the
# one-shot deploy container (python -m hello_pipeline.deploy, which registers the flows) and
# every flow run (the docker worker starts it with the deployment's job variables).
#
#   docker build -t hello-pipeline:local-dev examples/hello-pipeline
#
# A real app usually adds its own dependencies (pip/uv install) and is built and pushed to a
# registry by its own CI; see docs/deploying-flows.md.
ARG PREFECT_IMAGE_TAG=3.9.3-python3.14
FROM prefecthq/prefect:${PREFECT_IMAGE_TAG}

# the flows' code. The deploy runs in this folder, so the deployments' entrypoints
# (hello_pipeline/flows.py:...) and working directory are this folder in every flow run too.
WORKDIR /opt/hello
COPY hello_pipeline /opt/hello/hello_pipeline
ENV PYTHONPATH=/opt/hello
