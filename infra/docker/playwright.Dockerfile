# Replaces mcr.microsoft.com/playwright (unreachable on some networks); Docker Hub only.
FROM node:22-bookworm
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
COPY web/package.json /tmp/package.json
# exact @playwright/test version from web/package.json, so browsers match the project's runner
RUN V=$(node -p "require('/tmp/package.json').devDependencies['@playwright/test']") \
 && npm install -g @playwright/test@$V \
 && npx playwright install --with-deps chromium
