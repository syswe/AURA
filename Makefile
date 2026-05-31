.DEFAULT_GOAL := help
SHELL := /bin/bash
DEMO_NS := demo

help:  ## bu listeyi göster
	@grep -hE '^[a-zA-Z0-9_-]+:.*##' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*## "}{printf "  \033[36m%-18s\033[0m %s\n",$$1,$$2}'

## --- altyapı ---
redis-up:  ## host redis başlat
	docker start aura-redis 2>/dev/null || docker run -d --name aura-redis -p 6379:6379 redis:7-alpine
	@sleep 1 && redis-cli ping

redis-down:  ## host redis durdur/sil
	docker rm -f aura-redis 2>/dev/null || true

## --- demo-app (cluster) ---
demo-build:  ## order-api imajını derle + (deployment varsa) yeni tag ile yükle
	$(eval TAG := dev-$(shell date +%s))
	docker build -t aura/order-api:$(TAG) -t aura/order-api:dev services/demo-app
	@kubectl -n $(DEMO_NS) get deploy/order-api >/dev/null 2>&1 \
	  && kubectl -n $(DEMO_NS) set image deployment/order-api order-api=aura/order-api:$(TAG) && echo "rolled order-api -> $(TAG)" \
	  || echo "built :dev and :$(TAG) — run 'make demo-deploy'"

demo-deploy:  ## demo-app'i cluster'a kur
	kubectl apply -f infra/manifests/demo-app/
	kubectl -n $(DEMO_NS) rollout status deploy/order-api --timeout=120s || true

demo-load:  ## order-api'de yük başlat
	kubectl -n $(DEMO_NS) exec deploy/order-api -- python -c "import urllib.request as u; print(u.urlopen(u.Request('http://localhost:8000/load-test',method='POST')).read().decode())"

demo-down:  ## demo namespace sil
	kubectl delete ns $(DEMO_NS) --ignore-not-found

## --- toplama (host) ---
collect-up:  ## stern + events -> aura.logs.raw
	@bash infra/collect/collect_up.sh

collect-down:  ## collector'ları durdur
	@bash infra/collect/collect_down.sh

## --- pipeline servisleri (host) ---
detector:  ## anomaly detector'ı çalıştır
	uv run python -m aura_detector

correlator:  ## correlator API (port 8010)
	uv run uvicorn aura_correlator.app:app --port 8010

executor:  ## executor API (port 8020)
	uv run uvicorn aura_executor.app:app --port 8020

dashboard:  ## streamlit dashboard
	uv run streamlit run services/dashboard/src/aura_dashboard/app.py

mcp-smoke:  ## MCP server'ı tek başına test et
	uv run python -m aura_executor.mcp_smoke

## --- senaryolar + eval ---
scenario:  ## chaos enjekte et: make scenario S=bad-config
	bash scenarios/$(S)/inject.sh

scenario-cleanup:  ## senaryoyu temizle: make scenario-cleanup S=bad-config
	bash scenarios/$(S)/cleanup.sh

scenario-list:  ## senaryoları listele
	@ls -1 scenarios | grep -v README || true

eval:  ## tek senaryo eval: make eval S=bad-config
	uv run python services/anomaly-detector/tests/eval.py --scenario $(S)

eval-all:  ## 3 senaryoyu eval et
	@for s in bad-config db-down oom-kill; do uv run python services/anomaly-detector/tests/eval.py --scenario $$s; done

.PHONY: help redis-up redis-down demo-build demo-deploy demo-load demo-down collect-up collect-down detector correlator executor dashboard mcp-smoke scenario scenario-cleanup scenario-list eval eval-all
