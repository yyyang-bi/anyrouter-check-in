#!/usr/bin/env python3
"""
AnyRouter.top 自动签到脚本（中文 + Emoji 统一日志版）
"""

import asyncio
import hashlib
import json
import os
import sys
from datetime import datetime

import httpx
from dotenv import load_dotenv
from playwright.async_api import async_playwright

from utils.config import AccountConfig, AppConfig, load_accounts_config
from utils.notify import notify

load_dotenv()

BALANCE_HASH_FILE = 'balance_hash.txt'

# =========================
# 日志输出统一封装（核心）
# =========================
def log_system(msg): print(f'🚀 {msg}')
def log_time(msg): print(f'⏰ {msg}')
def log_info(msg): print(f'ℹ️ {msg}')
def log_process(msg): print(f'🔄 {msg}')
def log_success(msg): print(f'✅ {msg}')
def log_fail(msg): print(f'❌ {msg}')
def log_warn(msg): print(f'⚠️ {msg}')
def log_notify(msg): print(f'📢 {msg}')
def log_money(msg): print(f'💰 {msg}')
def log_stats(msg): print(f'📊 {msg}')


# =========================
# 余额 hash 处理
# =========================
def load_balance_hash():
	try:
		if os.path.exists(BALANCE_HASH_FILE):
			with open(BALANCE_HASH_FILE, 'r', encoding='utf-8') as f:
				return f.read().strip()
	except Exception:
		pass
	return None


def save_balance_hash(balance_hash):
	try:
		with open(BALANCE_HASH_FILE, 'w', encoding='utf-8') as f:
			f.write(balance_hash)
	except Exception as e:
		log_warn(f'保存余额缓存失败：{e}')


def generate_balance_hash(balances):
	simple_balances = {k: v['quota'] for k, v in balances.items()} if balances else {}
	balance_json = json.dumps(simple_balances, sort_keys=True, separators=(',', ':'))
	return hashlib.sha256(balance_json.encode('utf-8')).hexdigest()[:16]


def parse_cookies(cookies_data):
	if isinstance(cookies_data, dict):
		return cookies_data
	if isinstance(cookies_data, str):
		cookies_dict = {}
		for cookie in cookies_data.split(';'):
			if '=' in cookie:
				key, value = cookie.strip().split('=', 1)
				cookies_dict[key] = value
		return cookies_dict
	return {}


# =========================
# WAF Cookies
# =========================
async def get_waf_cookies_with_playwright(account_name, login_url, required_cookies):
	log_process(f'{account_name}：启动浏览器获取 WAF Cookies')

	async with async_playwright() as p:
		import tempfile
		with tempfile.TemporaryDirectory() as temp_dir:
			context = await p.chromium.launch_persistent_context(
				user_data_dir=temp_dir,
				headless=False,
				args=[
					'--disable-blink-features=AutomationControlled',
					'--disable-dev-shm-usage',
					'--no-sandbox',
				],
			)
			page = await context.new_page()
			try:
				log_process(f'{account_name}：访问登录页面')
				await page.goto(login_url, wait_until='networkidle')
				cookies = await page.context.cookies()

				waf_cookies = {
					c['name']: c['value']
					for c in cookies
					if c['name'] in required_cookies
				}

				if len(waf_cookies) != len(required_cookies):
					log_fail(f'{account_name}：WAF Cookies 不完整')
					return None

				log_success(f'{account_name}：WAF Cookies 获取成功')
				return waf_cookies
			except Exception as e:
				log_fail(f'{account_name}：获取 WAF Cookies 异常：{e}')
				return None
			finally:
				await context.close()


# =========================
# 核心签到逻辑
# =========================
def get_user_info(client, headers, user_info_url):
	try:
		resp = client.get(user_info_url, headers=headers, timeout=30)
		if resp.status_code == 200:
			data = resp.json()
			if data.get('success'):
				quota = round(data['data'].get('quota', 0) / 500000, 2)
				used = round(data['data'].get('used_quota', 0) / 500000, 2)
				return {
					'success': True,
					'quota': quota,
					'used': used,
				}
		return {'success': False}
	except Exception as e:
		return {'success': False, 'error': str(e)}


def execute_check_in(client, account_name, provider_config, headers):
	log_process(f'{account_name}：执行签到请求')
	resp = client.post(
		f'{provider_config.domain}{provider_config.sign_in_path}',
		headers=headers,
		timeout=30
	)

	if resp.status_code == 200:
		try:
			data = resp.json()
			if data.get('ret') == 1 or data.get('code') == 0 or data.get('success'):
				log_success(f'{account_name}：签到成功')
				return True
		except Exception:
			pass

	log_fail(f'{account_name}：签到失败（HTTP {resp.status_code}）')
	return False


async def check_in_account(account, index, app_config):
	name = account.get_display_name(index)
	log_process(f'开始处理 {name}')

	provider = app_config.get_provider(account.provider)
	if not provider:
		log_fail(f'{name}：服务商配置不存在')
		return False, None

	cookies = parse_cookies(account.cookies)
	all_cookies = cookies

	if provider.needs_waf_cookies():
		waf = await get_waf_cookies_with_playwright(
			name,
			f'{provider.domain}{provider.login_path}',
			provider.waf_cookie_names
		)
		if not waf:
			return False, None
		all_cookies = {**waf, **cookies}

	client = httpx.Client(http2=True)
	client.cookies.update(all_cookies)

	headers = {
		'User-Agent': 'Mozilla/5.0',
		provider.api_user_key: account.api_user,
	}

	user_info = get_user_info(client, headers, f'{provider.domain}{provider.user_info_path}')
	if user_info.get('success'):
		log_money(f'{name}：当前余额 ${user_info["quota"]}，已使用 ${user_info["used"]}')

	success = True
	if provider.needs_manual_check_in():
		success = execute_check_in(client, name, provider, headers)

	client.close()
	return success, user_info


# =========================
# 主流程
# =========================
async def main():
	log_system('AnyRouter 多账号自动签到启动')
	log_time(f'执行时间：{datetime.now().strftime("%Y-%m-%d %H:%M:%S")}')

	app_config = AppConfig.load_from_env()
	accounts = load_accounts_config()

	log_info(f'已加载 {len(accounts)} 个账号配置')

	success_count = 0
	results = {}

	for i, account in enumerate(accounts):
		ok, info = await check_in_account(account, i, app_config)
		if ok:
			success_count += 1
		results[i] = info

	log_stats(f'签到完成：成功 {success_count}/{len(accounts)}')

	if success_count == len(accounts):
		log_success('所有账号签到成功 🎉')
	else:
		log_warn('部分账号签到失败，请检查日志')

	sys.exit(0 if success_count else 1)


if __name__ == '__main__':
	asyncio.run(main())
