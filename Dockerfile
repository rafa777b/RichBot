FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOST=0.0.0.0
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --no-create-home richbot
COPY richbot ./richbot
COPY entrypoint.py .
# Na Railway o volume é montado como root. O entrypoint ajusta o dono do volume e abandona o root
# antes de carregar a aplicação. Sem volume, já começa como usuário comum.
USER 10001
CMD ["python", "entrypoint.py"]
