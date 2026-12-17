# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
PY = .isolated/bin/python
SRC = .source/bin/python
.PHONY: setup setup-source check test test-daily test-online demo probe web-install web-build web-test web-dev api
setup:
	python3 -m venv .isolated
	$(PY) -m pip install -i https://pypi.org/simple -r requirements.lock.txt
setup-source:
	python3 -m venv .source
	$(SRC) -m pip install -i https://pypi.org/simple -r source.lock.txt
check:
	$(PY) -m pip check
	$(SRC) -m pip check
test:
	$(PY) -m pytest -q
# G4-5 日常离线组：确认、计算、季度、权限、恢复、导出、取消、复算篡改（本机约 100 秒）
test-daily:
	$(PY) -m pytest -q tests/test_service_contract_v1.py tests/test_q3b_peer_and_screen.py \
		tests/test_q3c_dupont_and_compare.py tests/test_g2_13_quarter_research.py \
		tests/test_g3_2_data_access.py tests/test_g4_task_recovery.py \
		tests/test_g4_export_cache.py tests/test_g4_interruptions.py tests/test_g3_5_semantic_replay.py
# 可选联网组：向配置的服务发送数据并可能产生费用，先核实数据使用范围
test-online:
	$(PY) scripts/eval_intent_model.py --suite all --mode model --out reports/model.json
demo:
	$(PY) -m finance_lab.core
probe:
	$(SRC) scripts/probe.py 20231231 20221231 20241231
web-install:
	cd frontend && npm ci
web-build:
	cd frontend && npm run build
web-test:
	cd frontend && npm test
web-dev:
	cd frontend && npm run dev
api:
	$(PY) -m uvicorn finance_lab.api:app --host 127.0.0.1 --port 8000
