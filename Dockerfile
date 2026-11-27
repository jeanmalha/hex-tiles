# Lambda container image: FastAPI app run by the AWS Lambda Web Adapter.
FROM public.ecr.aws/docker/library/python:3.12-slim
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:0.9.1 /lambda-adapter /opt/extensions/lambda-adapter

WORKDIR /app
COPY requirements-lambda.txt .
RUN pip install --no-cache-dir -r requirements-lambda.txt

COPY hex_tiles.py claims.py app.py ./
COPY web ./web
COPY icons/aws ./icons/aws

ENV PORT=8080 \
    AWS_LWA_READINESS_CHECK_PATH=/api/services \
    PYTHONUNBUFFERED=1
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080", "--log-level", "warning", "--no-access-log"]
