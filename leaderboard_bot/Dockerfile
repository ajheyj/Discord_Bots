FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
    tesseract-ocr-ara tesseract-ocr-chi-sim tesseract-ocr-chi-tra tesseract-ocr-deu tesseract-ocr-fra \
    tesseract-ocr-ind tesseract-ocr-ita tesseract-ocr-jpn tesseract-ocr-kor tesseract-ocr-pol \
    tesseract-ocr-por tesseract-ocr-rus tesseract-ocr-spa tesseract-ocr-tha && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY player_language.py stat_icons.py stat_icon_features.json image_scan.py leaderboard_guide.py dm_submissions.py submission_results.py bot.py ocr.py store.py admin_commands.py audit_channel.py submission_replay.py player_panel.py queue_config.py durable_jobs.py storage_tools.py durable_service.py ocr_process.py ocr_runner.py ./
RUN useradd -m bot && mkdir /app/data && chown bot:bot /app/data
USER bot
CMD ["python", "bot.py"]
