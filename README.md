# Daily-NYT

A serverless application that fetches and converts the New York Times front page to JPEG format using AWS SAM (Serverless Application Model).

## Architecture

The front page is rendered once when it is published and cached, so a request never waits on NYT or on a PDF render.

1. A scheduled Lambda (`handler.refresh`) runs every 15 minutes. If the newest available edition is not in the cache yet, it fetches the PDF, converts it to JPEG and writes it to S3. Once that edition is cached, each run is a single S3 `HEAD` and exits.
2. CloudFront serves the JPEG from S3.
3. The original API Gateway endpoint (`handler.main`) still works. It returns the cached JPEG from S3 and only renders one itself if the cache is empty.

If NYT is slow or unavailable, the last good front page keeps being served.

This application uses:
- **AWS Lambda** (Python 3.12) - Fetches NYT front page PDF and converts to JPEG
- **EventBridge schedule** - Runs the refresh Lambda every 15 minutes
- **S3** - Holds the cached JPEG (`frontpage.jpg`)
- **CloudFront** - Serves the cached JPEG
- **API Gateway** - REST API endpoint that serves the same cached JPEG
- **Lambda Layer** - Poppler library for PDF processing
- **Custom Domain** - nyt.lachlanteale.com

## Prerequisites

- AWS CLI configured with appropriate credentials
- AWS SAM CLI installed ([Installation Guide](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/serverless-sam-cli-install.html))
- Python 3.12
- Docker (for building with --use-container)

## Local Development

### Install Dependencies

```bash
pip install -r requirements-dev.txt   # runtime deps (src/requirements.txt) + pytest
```

### Run Tests

```bash
pytest -q
```

The tests mock the NYT HTTP calls, the PDF render and S3, so no Poppler install or AWS credentials are needed locally.

### Build the Application

```bash
# Build locally
sam build

# Or build using Docker (recommended for consistent builds)
sam build --use-container
```

### Test Locally

```bash
# Start local API Gateway
sam local start-api

# Invoke function directly
sam local invoke MainFunction
```

### Validate Template

```bash
sam validate --lint
```

## Deployment

### Automated Deployment (GitHub Actions)

The application automatically deploys to AWS when code is pushed to the `master` or `main` branch.

**Required GitHub Secrets:**
- `AWS_ROLE_ARN` - ARN of IAM role for OIDC authentication (recommended)

**OR**

- `AWS_ACCESS_KEY_ID` - AWS Access Key
- `AWS_SECRET_ACCESS_KEY` - AWS Secret Key

### Manual Deployment

```bash
# Deploy using default configuration
sam deploy

# Deploy with guided prompts (first time)
sam deploy --guided

# Deploy to production environment
npm run deploy:prod
```

### NPM Scripts

```bash
npm run validate          # Validate SAM template
npm run build            # Build application locally
npm run build:container  # Build using Docker
npm run deploy           # Deploy to AWS
npm run deploy:prod      # Deploy to production
npm run deploy:guided    # Deploy with guided setup
npm run local:api        # Start local API Gateway
npm run local:invoke     # Invoke function locally
npm run logs             # Tail Lambda logs
npm run delete           # Delete CloudFormation stack
```

## API Endpoint

**Production URL:** https://nyt.lachlanteale.com/

**Method:** GET

**Response:** JPEG image (1440x2560, grayscale) of the NYT front page. API Gateway decodes the
Lambda's base64 body, so clients receive raw `image/jpeg` bytes.

| Status | Meaning |
|---|---|
| `200` | Image returned. `X-NYT-Date` header says which edition was served. |
| `503` | The cache is empty and no scan is available for today or the previous 2 days; retry after `Retry-After` seconds. |
| `500` | The cache is empty and the PDF was fetched but could not be rendered (see CloudWatch logs). |

Through CloudFront the edition is reported in the `x-amz-meta-nyt-date` header instead of `X-NYT-Date`.

NYT's CDN answers **HTTP 403** (not 404) for a day whose scan hasn't been uploaded yet — typically
until ~01:00–01:30 America/New_York. The handler treats any non-2xx / non-PDF response as "not
available" and falls back to the previous day, so the cache keeps yesterday's page until today's
is published and the endpoint stays up across midnight.

### Example Usage

```bash
curl -sS https://nyt.lachlanteale.com/ -o nyt_frontpage.jpg
```

## Project Structure

```
Daily-NYT/
├── .github/
│   └── workflows/
│       └── deploy.yml          # GitHub Actions workflow
├── layers/
│   └── poppler.zip            # Poppler PDF library Lambda Layer (not bundled into the function)
├── src/
│   ├── handler.py             # Lambda function code (CodeUri)
│   └── requirements.txt       # Runtime Python dependencies
├── tests/
│   └── test_handler.py        # Unit tests (run in CI before deploy)
├── requirements-dev.txt        # Dev/CI dependencies
├── template.yaml              # SAM template (CloudFormation)
└── samconfig.toml            # SAM CLI configuration
```

## Configuration

### Custom Domain Setup

By default the CloudFront distribution is created without a custom domain, and `nyt.lachlanteale.com` keeps pointing at API Gateway. The stack output `CacheDistributionDomain` is the CloudFront domain serving the cached JPEG.

To move the domain to CloudFront:

1. Request an ACM certificate for `nyt.lachlanteale.com` in `us-east-1` and validate it.
2. Remove the existing API Gateway custom domain for `nyt.lachlanteale.com`. An edge-optimised API Gateway domain holds the name on its own CloudFront distribution, and a name can only be attached to one distribution at a time.
3. Deploy with the certificate: `sam deploy --parameter-overrides CertificateArn=<arn>` (add the same flag to the deploy step in `.github/workflows/deploy.yml`).
4. Point the DNS record for `nyt.lachlanteale.com` at the `CacheDistributionDomain` output.

The domain is unavailable between steps 2 and 4.

### Environment Variables

Lambda environment variables can be configured in `template.yaml` under `Globals.Function.Environment.Variables`.

## Monitoring

View Lambda logs:

```bash
# Tail logs in real-time
npm run logs

# View logs in AWS CloudWatch Console
aws logs tail /aws/lambda/daily-nyt-main --follow
```

## Migration from Serverless Framework

This project was migrated from Serverless Framework to AWS SAM. Key changes:

- `serverless.yml` → `template.yaml` (SAM template)
- Removed Serverless Framework plugins
- Added GitHub Actions for CI/CD
- Simplified deployment process
- Better CloudFormation integration

## Troubleshooting

### Build Issues

If you encounter build issues, try using Docker:

```bash
sam build --use-container
```

### Deployment Issues

Check CloudFormation stack events:

```bash
aws cloudformation describe-stack-events --stack-name daily-nyt-prod
```

### Lambda Issues

Check Lambda logs:

```bash
npm run logs
```

## License

See [LICENSE.txt](LICENSE.txt) for details.

## Author

MrTeale
