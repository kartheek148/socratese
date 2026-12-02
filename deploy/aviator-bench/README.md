# Aviator benchmark stack (CA-M1a)

A pinned, isolated Content Aviator ADT for the Experience Engine benchmark. **Nothing here changes Aviator.**
Files are a compose override, a non-secret env file and a checkpoint decoder; the Aviator source is a separate clone.

```
git clone <aviator_adt> ~/ca-work/aviator && git -C ~/ca-work/aviator checkout 0bacebd9
cp deploy/aviator-bench/{docker-compose.ca.yml,ca.env} ~/ca-work/aviator/
cd ~/ca-work/aviator
export GOOGLE_APPLICATION_CREDENTIALS=/path/to/vertex-credentials.json      # never commit
docker compose -f docker-compose.dev.yml -f docker-compose.ca.yml -p ca up -d --wait
docker compose -f docker-compose.dev.yml -f docker-compose.ca.yml -p ca --profile migration run --rm --no-deps schema-migration
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:33000/docs        # 200 when ready
```
Ports (loopback only): app 33000, Postgres 35432, RabbitMQ 35672/35673. Container names are prefixed `ca-`.

Notes
* The image is built locally from `docker-compose.dev.yml`; the corporate artifactory is needed to rebuild it, so the override
  reuses `aviator_adt-aviator:latest` and bind-mounts the pinned `./src` over it (as the dev compose already does).
  Record the image id in every run's config hash.
* `.env` files are not used (organisation policy); `ca.env` sets only `LLM_TEMPERATURE=0`.
* `decode_run.py` runs **inside** the Aviator container (`docker cp` then `docker exec ca-aviator python /tmp/decode_run.py <thread_id>`)
  to read the plan and tool calls from the LangGraph checkpoint tables, so the Experience Engine needs no langgraph dependency.
