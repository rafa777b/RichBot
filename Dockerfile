FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOST=0.0.0.0
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt && useradd --uid 10001 --no-create-home richbot
COPY richbot ./richbot
COPY entrypoint.py .
# Na Railway o volume é montado como root. O entrypoint ajusta o dono do volume e abandona o root
# antes de carregar a aplicação. Sem volume, já começa como usuário comum.
USER 10001
CMD ["python", "entrypoint.py"]
