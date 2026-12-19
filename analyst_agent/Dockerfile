FROM python:3.12-slim

WORKDIR /app

COPY analyst_agent/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY grillo_service_auth.py ./
COPY grillo_contracts ./grillo_contracts
COPY analyst_agent/app ./app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
