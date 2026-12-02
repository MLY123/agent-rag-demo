FROM python:3.11-slim

WORKDIR /app

# 本项目零第三方依赖，无需 pip install
COPY agent_rag_demo ./agent_rag_demo
COPY tests ./tests
COPY README.md .

ENV PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8

# 默认跑完整演示；也可覆盖为 eval / ask
CMD ["python", "-m", "agent_rag_demo", "demo"]
