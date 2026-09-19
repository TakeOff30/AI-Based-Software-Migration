FROM mirror.gcr.io/python:3.12.11

ENV PIP_INDEX_URL=http://localhost:5000/snapshot/2025-07-31
ENV PIP_TRUSTED_HOST=localhost

WORKDIR /work

COPY cynepton__deploy-flask-app-to-eks .

RUN bash /work/setup_cynepton__deploy-flask-app-to-eks.sh

ENTRYPOINT ["bash"]
CMD ["/work/test_cynepton__deploy-flask-app-to-eks.sh"]
