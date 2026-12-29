FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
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
