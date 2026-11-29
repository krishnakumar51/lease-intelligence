# Stage 1: build the React UI
# the same Node line as in .github/workflows/ci.yml
FROM node:22-alpine AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# Stage 2: API + built UI in one image (one deployable unit for free hosting)
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install .
COPY data ./data
COPY examples ./examples
COPY --from=ui /ui/dist ./frontend/dist
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request as u; u.urlopen('http://localhost:8000/health')" || exit 1
CMD ["leaseintel", "serve", "--host", "0.0.0.0", "--port", "8000"]
