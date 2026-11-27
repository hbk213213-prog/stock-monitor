# 从哪里来就装到哪里 —— Hermes 插件目录
install:
	@mkdir -p "$(HOME)/.hermes/plugins"
	@rm -rf "$(HOME)/.hermes/plugins/stock-monitor"
	@cp -R . "$(HOME)/.hermes/plugins/stock-monitor"
	@rm -rf "$(HOME)/.hermes/plugins/stock-monitor/.git" \
	       "$(HOME)/.hermes/plugins/stock-monitor/.github"
	@echo "installed → ~/.hermes/plugins/stock-monitor"
	@echo "next: hermes plugins validate ~/.hermes/plugins/stock-monitor"
	@echo "      hermes plugins enable   stock-monitor"

test:
	python3 -m unittest discover -s tests

# 六个市场各取一个真实标的，确认数据源都通
smoke:
	python3 -m stock_monitor quote 600519 hk00700 AAPL 510300 fund:000001 BTC

serve:
	hermes stock-monitor serve

.PHONY: install test smoke serve
