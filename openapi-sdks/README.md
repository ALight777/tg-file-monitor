# HDHive OpenAPI SDK Sources

## Included Packages

- `go/`
- `python/`
- `node/`

## Shared OAuth Lifecycle Rules

- Build the authorize URL with `client_id`, `redirect_uri`, `state`, optional `scope`, and optional `response_mode`.
- Exchange the authorization code on the server side with `X-API-Key: <app-secret>`.
- When a business request fails with `OPENAPI_REFRESH_REQUIRED`, refresh once and retry once.
- When refresh fails with `OPENAPI_REAUTH_REQUIRED`, send the user back through OAuth authorization again.
- For `webhook` callback mode, verify `X-HDHive-Signature` before trusting the delivered `code`.

## Packaging Output Contract

- Each language directory is self-contained and can be zipped directly.
- The web packaging script stages these directories under `go/`, `python/`, and `node/`.
- README examples should match the public methods exposed by the packaged SDK files.

## Verification Commands

- Go: `go test ./...`
- Python: `python -m py_compile hdhive_openapi.py && python -m unittest -v test_hdhive_openapi.py`
- Node: `node --check index.js && node --test index.test.mjs`
