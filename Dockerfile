FROM docker.io/debian:oldstable-20261123-slim as install

RUN apt-get update && apt-get install -y python3-pip git pipenv
ENV LANG C.UTF-8
ENV LC_ALL C.UTF-8
ENV PIPENV_VENV_IN_PROJECT yes
COPY Pipfile Pipfile.lock feedmixer_api.py feedmixer_wsgi.py feedmixer.py /app/

WORKDIR /app/
RUN pipenv sync && apt purge
RUN pipenv run pip3 install gunicorn

# build layer without git:
# (we still need pip because newer pipenv apparently depend on it)
FROM docker.io/debian:oldstable-20261123-slim
ENV LANG C.UTF-8
ENV LC_ALL C.UTF-8
ENV PIPENV_VENV_IN_PROJECT yes

RUN apt-get update && apt-get install -y python3-pip python3-distutils pipenv
copy --from=install /app/ /app
copy --from=install /usr/local/lib/python3.11/dist-packages/ /usr/local/lib/python3.11/dist-packages/

RUN chown nobody /app/
RUN chmod 777 /app/
WORKDIR /app/

USER nobody
ENTRYPOINT ["pipenv", "run", "gunicorn"]
CMD ["-b", ":8000", "feedmixer_wsgi"]
