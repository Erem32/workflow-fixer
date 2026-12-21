# The website as a container image. Try it on your own computer:
#   docker build -t workflow-fixer .
#   docker run --rm -p 8000:8000 --read-only --memory 512m workflow-fixer

# Python 3.12, as in our CI. The digest (sha256) names exactly one image, the tag could change.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS build
COPY requirements.txt requirements-build.txt ./
# --require-hashes: a package that isn't exactly the one we chose is refused.
RUN pip install --no-cache-dir --require-hashes --only-binary :all: -r requirements-build.txt
# The scheduler comes as source, so pip must build it. --no-build-isolation: with the tool from the
# line above. Otherwise pip would download the newest one itself, without checking a hash.
RUN pip install --no-cache-dir --require-hashes --only-binary :all: --no-build-isolation \
    --target /app -r requirements.txt
COPY src/workflow_fixer /app/workflow_fixer
RUN python -m compileall -q /app/workflow_fixer

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
# The files belong to the admin user, so the website can read its own program but not change it.
COPY --from=build /app /app
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
EXPOSE 8000
# --no-proxy-headers: web/visitors.py decides itself which part of X-Forwarded-For to believe.
CMD ["python", "-m", "uvicorn", "workflow_fixer.web.app:app", \
     "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-server-header"]
