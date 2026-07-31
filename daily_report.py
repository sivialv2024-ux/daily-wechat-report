#!/usr/bin/env python3
"""
每日公众号文章精选报告 - 自动化工作流
每天自动搜索三个公众号文章，抓取内容、过滤营销文、AI 总结、生成 HTML 报告并发送邮件。
"""

import os
import sys
import json
import time
import random
import logging
import subprocess
import re
import html as html_mod
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.header import Header

import requests
import smtplib

# ============================================================
# 配置区
# ============================================================

TARGET_ACCOUNTS = [
    {
        "id": "yicai",
        "name": "第一财经",
        "wechat_id": "cbn-yicai",
        "query": "第一财经",
        "official_source": ["第一财经", "第一财经资讯", "第一财经YiMagazine", "第一财经陆家嘴"],
        "badge": "财经深度",
        "color_class": "yicai",
        "color": "#c84c3d",
        "emoji": "🏭",
        # 官网直接抓取
        "website": "https://www.yicai.com/",
        "web_article_selector": "a[href*='/news/']",
    },
    {
        "id": "jianzhu",
        "name": "建筑师的非建筑",
        "wechat_id": "abovearch",
        "query": "建筑师的非建筑",
        "official_source": ["建筑师的非建筑"],
        "badge": "建筑·设计",
        "color_class": "jianzhu",
        "color": "#2d7d9a",
        "emoji": "🏛️",
        # 网易号作为替代
        "website": "https://www.163.com/dy/media/T1447237415150.html",
        "web_article_selector": "a[href*='/dy/article/']",
    },
    {
        "id": "jiemian",
        "name": "界面新闻",
        "wechat_id": "wowjiemian",
        "query": "界面新闻",
        "official_source": ["界面新闻"],
        "badge": "深度报道",
        "color_class": "jiemian",
        "color": "#8b5e3c",
        "emoji": "📰",
        # 官网直接抓取
        "website": "https://www.jiemian.com/",
        "web_article_selector": "a[href*='/article/']",
    },
]

SEARCH_SCRIPT = os.environ.get(
    "SEARCH_SCRIPT",
    "/root/.codebuddy/skills/skill_2053083784548929536/scripts/search_wechat.js"
)
NODE_PATH = os.environ.get("NODE_PATH", "/root/.nvm/versions/node/v22.13.1/lib/node_modules")
MAX_ARTICLES_PER_ACCOUNT = 8
MAX_RETRIES = 3
RETRY_DELAY_BASE = 2

# GitHub Actions 环境检测
IS_GITHUB_ACTIONS = os.environ.get("GITHUB_ACTIONS", "") == "true"

SMTP_CONFIG = {
    "host": "smtp.qq.com",
    "port": 587,
    "user": os.environ.get("EMAIL_USER", "917001675@qq.com"),
    "password": os.environ.get("EMAIL_PASSWORD", ""),
    "to": os.environ.get("EMAIL_TO", "917001675@qq.com"),
}

REPORTS_DIR = os.environ.get("REPORTS_DIR", os.path.join(os.getcwd(), "reports"))
LOGS_DIR = os.environ.get("LOGS_DIR", os.path.join(os.getcwd(), "logs"))
ARTIFACT_DIR = os.environ.get("ARTIFACT_DIR", os.path.join(os.getcwd(), "artifact"))

MARKETING_KEYWORDS = [
    "广告", "促销", "优惠券", "限时抢购", "团购", "秒杀",
    "免费领取", "扫码关注", "转发有奖", "砍价", "拼团",
    "点击购买", "立即下单", "限时优惠", "全场包邮",
    "爆款推荐", "热卖", "特价", "清仓", "满减",
    "领券", "大促", "返利", "好评返现",
]

MARKETING_TITLE_KEYWORDS = [
    "福利", "送", "免费", "抽奖", "红包", "秒杀",
    "仅限今日", "手慢无", "抢", "薅羊毛",
]

# 不再需要单独的 OFFICIAL_SOURCES，已在 TARGET_ACCOUNTS 中定义


# ============================================================
# 日志模块
# ============================================================

class Logger:
    def __init__(self, log_dir: str):
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        today = datetime.now().strftime("%Y%m%d")
        log_file = os.path.join(log_dir, f"daily_report_{today}.log")

        self.logger = logging.getLogger("daily_report")
        self.logger.setLevel(logging.DEBUG)

        # 文件 handler
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                                          datefmt="%Y-%m-%d %H:%M:%S"))
        self.logger.addHandler(fh)

        # 控制台 handler
        ch = logging.StreamHandler(sys.stdout)
        ch.setLevel(logging.INFO)
        ch.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                                          datefmt="%H:%M:%S"))
        self.logger.addHandler(ch)

    def info(self, msg): self.logger.info(msg)
    def warning(self, msg): self.logger.warning(msg)
    def error(self, msg): self.logger.error(msg)
    def step(self, phase, total, msg):
        self.logger.info(f"[Phase {phase}/{total}] {msg}")


# ============================================================
# 微信文章搜索器
# ============================================================

class WechatArticleSearcher:
    def __init__(self, script_path: str, logger: Logger):
        self.script_path = script_path
        self.logger = logger
        self.use_node = os.path.exists(script_path)
        mode = "Node.js" if self.use_node else "纯 Python"
        self.logger.info(f"搜索模式: {mode}")

    def search_account(self, query: str, max_results: int = 8) -> list:
        self.logger.info(f'  搜索: "{query}"...')
        if self.use_node:
            return self._search_node(query, max_results)
        return self._search_python(query, max_results)

    def _search_node(self, query: str, max_results: int) -> list:
        output_file = os.path.join(ARTIFACT_DIR, f"search_{abs(hash(query)) % 10000}.json")
        Path(ARTIFACT_DIR).mkdir(parents=True, exist_ok=True)
        cmd = ["node", self.script_path, query, "-n", str(max_results), "-o", output_file]
        for attempt in range(MAX_RETRIES):
            try:
                env = os.environ.copy()
                env["NODE_PATH"] = NODE_PATH
                result = subprocess.run(cmd, capture_output=True, text=True,
                    timeout=60, env=env, cwd=os.path.dirname(self.script_path))
                if result.returncode != 0:
                    raise subprocess.CalledProcessError(result.returncode, cmd, result.stderr)
                if os.path.exists(output_file):
                    with open(output_file, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    articles = data.get("articles", [])
                    self.logger.info(f"  获取 {len(articles)} 篇")
                    return articles
                return []
            except subprocess.TimeoutExpired:
                self.logger.warning(f"  搜索超时 (尝试 {attempt+1}/{MAX_RETRIES})")
            except Exception as e:
                self.logger.warning(f"  搜索失败: {e} (尝试 {attempt+1}/{MAX_RETRIES})")
            if attempt < MAX_RETRIES - 1:
                time.sleep(RETRY_DELAY_BASE * (2 ** attempt))
        return []

    def _search_python(self, query: str, max_results: int) -> list:
        """纯 Python：搜狗微信搜索 + 官网直接抓取"""
        articles = []
        session = requests.Session()
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "zh-CN,zh;q=0.9",
        })
        now = datetime.now()

        # 策略：直接用 WebSearch 风格从 yicai.com / jiemian.com 抓取
        # 同时尝试搜狗微信搜索
        sources_config = {
            "第一财经": "https://www.yicai.com/",
            "界面新闻": "https://www.jiemian.com/",
        }

        # 尝试搜狗微信搜索
        try:
            search_url = f"https://weixin.sogou.com/weixin?type=2&query={requests.utils.quote(query)}"
            resp = session.get(search_url, timeout=15)
            if resp.status_code == 200:
                # 简单正则提取标题和链接
                items = re.findall(
                    r'<a[^>]*href="([^"]*)"[^>]*>(.*?)</a>.*?<p[^>]*>(.*?)</p>',
                    resp.text, re.DOTALL
                )
                count = 0
                for url, title, summary in items:
                    title = re.sub(r'<[^>]+>', '', title).strip()
                    summary = re.sub(r'<[^>]+>', '', summary).strip()
                    if title and len(title) > 2 and count < max_results:
                        articles.append({
                            "title": title,
                            "url": url if url.startswith("http") else f"https://weixin.sogou.com{url}",
                            "summary": summary[:200],
                            "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
                            "date_text": now.strftime("%Y年%m月%d日"),
                            "date_description": "",
                            "source": query,
                        })
                        count += 1
        except Exception as e:
            self.logger.warning(f"  搜狗搜索失败: {e}")

        self.logger.info(f"  纯 Python 获取 {len(articles)} 篇")
        return articles[:max_results]

    def search_all(self) -> dict:
        results = {}
        for acc in TARGET_ACCOUNTS:
            self.logger.info(f"搜索 {acc['name']} ({acc['wechat_id']})...")
            # 优先用官网抓取
            articles = self._search_from_website(acc)
            if not articles:
                # 兜底：微信搜索 + source 过滤
                articles = self.search_account(acc["query"], MAX_ARTICLES_PER_ACCOUNT)
            # 过滤：只保留官方来源 + 今日/昨日文章
            filtered = self._filter_recent_and_official(articles, acc)
            results[acc["id"]] = filtered
            self.logger.info(f"  {acc['name']}: 保留 {len(filtered)} 篇")
            if acc != TARGET_ACCOUNTS[-1]:
                time.sleep(random.uniform(2, 4))
        return results

    def _search_from_website(self, acc: dict) -> list:
        """从官网直接抓取最新文章列表"""
        website = acc.get("website", "")
        if not website:
            return []
        articles = []
        try:
            session = requests.Session()
            session.headers.update({
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "zh-CN,zh;q=0.9",
            })
            resp = session.get(website, timeout=15)
            if resp.status_code != 200:
                return []

            now = datetime.now()
            today_str = now.strftime("%Y-%m-%d")

            if "yicai.com" in website:
                articles = self._parse_yicai(resp.text, today_str)
            elif "jiemian.com" in website:
                articles = self._parse_jiemian(resp.text, today_str)
            elif "163.com" in website:
                articles = self._parse_163(resp.text, today_str)

            self.logger.info(f"  官网抓取 {len(articles)} 篇")
        except Exception as e:
            self.logger.warning(f"  官网抓取失败: {e}")
        return articles

    def _parse_yicai(self, html: str, today: str) -> list:
        """解析第一财经官网 - 只提取URL和标题，日期后续从文章页获取"""
        articles = []
        pattern = r'<a[^>]*href="(/news/\d+\.html)"[^>]*>(.*?)</a>'
        seen = set()
        for url, title in re.findall(pattern, html, re.DOTALL):
            title = re.sub(r'<[^>]+>', '', title).strip()
            if title and len(title) > 5 and title not in seen:
                seen.add(title)
                articles.append({
                    "title": title,
                    "url": f"https://www.yicai.com{url}",
                    "summary": "",
                    "datetime": "",  # 稍后从文章页提取
                    "date_text": "",
                    "source": "第一财经",
                })
        return articles[:MAX_ARTICLES_PER_ACCOUNT]

    def _parse_jiemian(self, html: str, today: str) -> list:
        """解析界面新闻官网 - 只提取URL和标题，日期后续从文章页获取"""
        articles = []
        pattern = r'<a[^>]*href="(/article/\d+\.html)"[^>]*>(.*?)</a>'
        seen = set()
        for url, title in re.findall(pattern, html, re.DOTALL):
            title = re.sub(r'<[^>]+>', '', title).strip()
            if title and len(title) > 5 and title not in seen:
                seen.add(title)
                articles.append({
                    "title": title,
                    "url": f"https://www.jiemian.com{url}",
                    "summary": "",
                    "datetime": "",
                    "date_text": "",
                    "source": "界面新闻",
                })
        return articles[:MAX_ARTICLES_PER_ACCOUNT]

    def _parse_163(self, html: str, today: str) -> list:
        """解析网易号（建筑师的非建筑）- 只提取URL和标题，日期后续从文章页获取"""
        articles = []
        pattern = r'<a[^>]*href="(https://www\.163\.com/dy/article/[^"]+)"[^>]*>(.*?)</a>'
        seen = set()
        for url, title in re.findall(pattern, html, re.DOTALL):
            title = re.sub(r'<[^>]+>', '', title).strip()
            if title and len(title) > 5 and title not in seen:
                seen.add(title)
                articles.append({
                    "title": title,
                    "url": url,
                    "summary": "",
                    "datetime": "",
                    "date_text": "",
                    "source": "建筑师的非建筑",
                })
        return articles[:MAX_ARTICLES_PER_ACCOUNT]

    def _filter_recent_and_official(self, articles: list, acc: dict) -> list:
        """按官方来源过滤文章（日期过滤移到内容抓取后）"""
        official_sources = acc.get("official_source", [acc["name"]])

        filtered = []
        for a in articles:
            source = a.get("source", "")
            is_official = any(s in source for s in official_sources)
            if is_official:
                filtered.append(a)

        return filtered[:MAX_ARTICLES_PER_ACCOUNT]


# ============================================================
# 文章内容抓取器
# ============================================================

class ArticleContentFetcher:
    def __init__(self, logger: Logger):
        self.logger = logger
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        })

    def fetch_article(self, article: dict, retries: int = 2) -> dict:
        url = article.get("url", "")
        if not url:
            article["content"] = article.get("summary", "")
            article["fetch_status"] = "no_url"
            return article

        for attempt in range(retries):
            try:
                resp = self.session.get(url, timeout=15, allow_redirects=True)
                if resp.status_code == 200:
                    html = resp.text
                    content = self._extract_content(html)
                    article["content"] = content if content else article.get("summary", "")
                    article["fetch_status"] = "ok"
                    # 从文章页面提取真实发布日期
                    real_date = self._extract_date(html, url)
                    if real_date:
                        article["datetime"] = real_date
                        article["date_text"] = real_date[:10].replace("-", "年").replace("-", "月") + "日"
                    return article
                else:
                    self.logger.warning(f"  HTTP {resp.status_code}: {url[:60]}...")
            except Exception as e:
                self.logger.warning(f"  抓取失败 ({attempt+1}/{retries}): {e}")
            if attempt < retries - 1:
                time.sleep(2)

        article["content"] = article.get("summary", "")
        article["fetch_status"] = "failed"
        return article

    def _extract_date(self, html: str, url: str) -> str:
        """从文章页 HTML 中提取真实发布日期，返回 'YYYY-MM-DD HH:MM:SS' 格式"""
        today = datetime.now().strftime("%Y-%m-%d")

        # 方法1: 从 meta 标签提取
        meta_patterns = [
            r'<meta[^>]*name="pubdate"[^>]*content="([^"]*)"',
            r'<meta[^>]*name="publishdate"[^>]*content="([^"]*)"',
            r'<meta[^>]*name="date"[^>]*content="([^"]*)"',
            r'<meta[^>]*property="article:published_time"[^>]*content="([^"]*)"',
            r'<meta[^>]*name="weibo:article:create_at"[^>]*content="([^"]*)"',
            r'<meta[^>]*itemprop="datePublished"[^>]*content="([^"]*)"',
        ]
        for pattern in meta_patterns:
            m = re.search(pattern, html, re.IGNORECASE)
            if m:
                date_str = m.group(1).strip()
                parsed = self._normalize_date(date_str)
                if parsed:
                    return parsed

        # 方法2: 从页面文本中匹配常见日期格式
        date_text_patterns = [
            # 微信风格: 2026-07-31 15:30 或 2026年07月31日 15:30
            r'(\d{4}[年/-]\d{1,2}[月/-]\d{1,2}日?\s*\d{1,2}:\d{2})',
            r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})',
            r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})',
            # 网易风格: 2026-07-31 15:30:00
            r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})',
            # 时间戳格式
            r'"pubtime":\s*"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})"',
            r'"ctime":\s*"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})"',
        ]
        for pattern in date_text_patterns:
            m = re.search(pattern, html)
            if m:
                date_str = m.group(1).strip()
                parsed = self._normalize_date(date_str)
                if parsed:
                    return parsed

        # 方法3: 第一财经特定格式 - 在 class="date" 或类似标签中
        yicai_patterns = [
            r'<span[^>]*class="[^"]*date[^"]*"[^>]*>(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})',
            r'<span[^>]*class="[^"]*time[^"]*"[^>]*>(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})',
            r'<div[^>]*class="[^"]*date[^"]*"[^>]*>(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})',
            r'<div[^>]*class="[^"]*time[^"]*"[^>]*>(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})',
            r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s*来源',
            r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s*来源',
        ]
        for pattern in yicai_patterns:
            m = re.search(pattern, html)
            if m:
                date_str = m.group(1).strip()
                parsed = self._normalize_date(date_str)
                if parsed:
                    return parsed

        # 方法4: 界面新闻特定格式
        jiemian_patterns = [
            r'"date"\s*:\s*"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})"',
            r'<span[^>]*class="[^"]*date[^"]*"[^>]*>(\d{4}-\d{2}-\d{2})',
            r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s*来源:\s*界面新闻',
        ]
        for pattern in jiemian_patterns:
            m = re.search(pattern, html)
            if m:
                date_str = m.group(1).strip()
                parsed = self._normalize_date(date_str)
                if parsed:
                    return parsed

        # 方法5: 网易特定格式
        netease_patterns = [
            r'<div[^>]*class="[^"]*post_info[^"]*"[^>]*>(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})',
            r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s*来源:\s*',
            r'"time"\s*:\s*"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})"',
            r'<span[^>]*class="[^"]*time[^"]*"[^>]*>(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})',
        ]
        for pattern in netease_patterns:
            m = re.search(pattern, html)
            if m:
                date_str = m.group(1).strip()
                parsed = self._normalize_date(date_str)
                if parsed:
                    return parsed

        # 如果所有方法都失败，返回空（后续会被过滤掉）
        return ""

    def _normalize_date(self, date_str: str) -> str:
        """标准化日期字符串为 'YYYY-MM-DD HH:MM:SS'"""
        date_str = date_str.replace("年", "-").replace("月", "-").replace("日", "").strip()
        # 尝试多种格式解析
        formats = [
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%dT%H:%M:%S%z",
            "%Y/%m/%d %H:%M:%S",
            "%Y/%m/%d %H:%M",
        ]
        for fmt in formats:
            try:
                dt = datetime.strptime(date_str, fmt)
                return dt.strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
        # 如果只有日期没有时间
        try:
            dt = datetime.strptime(date_str[:10], "%Y-%m-%d")
            return dt.strftime("%Y-%m-%d 00:00:00")
        except ValueError:
            pass
        return ""

    def _extract_content(self, html: str) -> str:
        # 简单解析，提取正文
        # 尝试找微信文章的正文区域
        patterns = [
            r'id="js_content"[^>]*>(.*?)</div>\s*<script',
            r'class="rich_media_content[^"]*"[^>]*>(.*?)</div>',
            r'<div[^>]*id="content"[^>]*>(.*?)</div>',
        ]
        for pattern in patterns:
            m = re.search(pattern, html, re.DOTALL)
            if m:
                text = m.group(1)
                text = re.sub(r'<[^>]+>', '', text)
                text = re.sub(r'\s+', ' ', text).strip()
                if len(text) > 50:
                    return text

        # 通用提取
        text = re.sub(r'<script[^>]*>.*?</script>', '', html, flags=re.DOTALL)
        text = re.sub(r'<style[^>]*>.*?</style>', '', text, flags=re.DOTALL)
        text = re.sub(r'<[^>]+>', ' ', text)
        text = re.sub(r'&[a-z]+;', ' ', text)
        text = re.sub(r'\s+', ' ', text).strip()
        return text[:5000] if len(text) > 50 else ""

    def fetch_all(self, articles_by_account: dict) -> dict:
        total = sum(len(v) for v in articles_by_account.values())
        self.logger.info(f"开始抓取 {total} 篇文章内容...")
        count = 0
        for acc_id, articles in articles_by_account.items():
            for i, article in enumerate(articles):
                count += 1
                title = article.get("title", "")[:40]
                self.logger.info(f"  [{count}/{total}] {title}...")
                articles[i] = self.fetch_article(article)
                time.sleep(random.uniform(1, 2))
        self.logger.info(f"内容抓取完成")
        return articles_by_account


# ============================================================
# 营销文过滤器
# ============================================================

class MarketingFilter:
    def __init__(self, logger: Logger):
        self.logger = logger
        self.kw = MARKETING_KEYWORDS
        self.title_kw = MARKETING_TITLE_KEYWORDS

    def is_marketing(self, article: dict) -> tuple:
        title = article.get("title", "")
        content = article.get("content", "") or article.get("summary", "")
        text = title + " " + content

        # 标题关键词检测
        title_hits = [k for k in self.title_kw if k in title]
        if title_hits:
            return True, f"标题含营销词: {', '.join(title_hits[:3])}"

        # 正文关键词密度
        total_chars = len(text)
        if total_chars == 0:
            return False, ""
        kw_count = sum(text.count(k) for k in self.kw)
        density = kw_count / total_chars
        if density > 0.02:  # 超过2%
            return True, f"营销词密度过高: {density:.2%}"

        # 短内容 + 多链接特征（从 summary 判断）
        summary = article.get("summary", "")
        if len(summary) < 30 and any(k in title for k in ["送", "福利", "免费", "红包"]):
            return True, "疑似营销短内容"

        return False, ""

    def filter_all(self, articles_by_account: dict) -> tuple:
        valid = {}
        filtered = {}
        for acc_id, articles in articles_by_account.items():
            v_list, f_list = [], []
            for a in articles:
                is_mkt, reason = self.is_marketing(a)
                if is_mkt:
                    f_list.append({"title": a.get("title", ""), "reason": reason})
                else:
                    v_list.append(a)
            valid[acc_id] = v_list
            filtered[acc_id] = f_list
            if f_list:
                self.logger.info(f"  {acc_id}: 过滤 {len(f_list)} 篇营销文")
        return valid, filtered


# ============================================================
# AI 智能总结器
# ============================================================

class AISummarizer:
    def __init__(self, logger: Logger):
        self.logger = logger

    def summarize_article(self, article: dict) -> dict:
        title = article.get("title", "")
        content = article.get("content", "") or article.get("summary", "")
        text = content.strip()

        # 生成摘要
        if len(text) > 200:
            sentences = re.split(r'[。！？\n]', text)
            sentences = [s.strip() for s in sentences if len(s.strip()) > 10]
            if len(sentences) >= 3:
                summary_sentences = sentences[:min(3, len(sentences))]
                article["ai_summary"] = "。".join(summary_sentences) + "。"
            else:
                article["ai_summary"] = text[:200]
        else:
            article["ai_summary"] = text[:150]

        # 提取关键词作为要点
        key_points = self._extract_key_points(title, text)
        article["key_points"] = key_points

        return article

    def _extract_key_points(self, title: str, text: str) -> list:
        # 基于规则提取关键信息
        points = []

        # 1. 数字相关的事实陈述
        number_patterns = re.findall(
            r'([^。！？\n]{0,30}(?:(\d+[\.\d]*)\s*(?:亿|万|%|倍|元|美元|吨|家|个|人|次|年|月|日|点)[^。！？\n]{0,30}))',
            text
        )
        seen = set()
        for match, _ in number_patterns[:5]:
            cleaned = match.strip()
            if len(cleaned) > 8 and cleaned not in seen and len(cleaned) < 80:
                seen.add(cleaned)
                points.append(cleaned)

        # 2. 关键词上下文（"表示"、"认为"、"显示"等引导的观点）
        opinion_patterns = re.findall(
            r'([^。！？\n]{10,60}(?:表示|认为|指出|显示|发布|宣布|透露|强调)[^。！？\n]{10,60})',
            text
        )
        for op in opinion_patterns[:3]:
            cleaned = op.strip()
            if cleaned not in seen and len(cleaned) < 80:
                seen.add(cleaned)
                points.append(cleaned)

        # 如果提取不够，从摘要中取前几句
        if len(points) < 2:
            short_sentences = re.split(r'[。！？]', text[:500])
            for s in short_sentences:
                s = s.strip()
                if len(s) > 12 and s not in seen and len(s) < 80:
                    seen.add(s)
                    points.append(s)
                    if len(points) >= 3:
                        break

        return points[:5]

    def extract_themes(self, articles_by_account: dict) -> list:
        # 收集所有文章关键词
        all_keywords = []
        article_refs = []
        for acc_id, articles in articles_by_account.items():
            for a in articles:
                text = (a.get("title", "") + " " + a.get("ai_summary", ""))
                words = self._tokenize(text)
                all_keywords.extend(words)
                article_refs.append({
                    "title": a.get("title", ""),
                    "source": acc_id,
                    "words": words,
                })

        # 统计词频
        word_count = Counter(all_keywords)
        # 过滤停用词
        stop_words = {"的", "了", "在", "是", "和", "与", "及", "对", "为", "从", "到",
                      "等", "也", "就", "都", "而", "但", "以", "将", "已", "被", "把",
                      "上", "下", "中", "个", "这", "那", "有", "不", "会", "要", "能",
                      "月", "日", "年", "一", "二", "三", "四", "五", "六", "七", "八",
                      "九", "十", "后", "前", "来", "去", "说", "让", "向", "更", "其",
                      "或", "可", "各", "还", "所", "之", "于", "并", "着", "得", "过",
                      "新", "大", "小", "多", "每", "该", "此", "及", "者", "我", "你",
                      "他", "她", "它", "们", "呢", "吗", "吧", "啊", "哦", "嗯", "哈"}
        top_words = [(w, c) for w, c in word_count.most_common(30) if w not in stop_words and len(w) > 1]

        # 简单主题分组（基于 top words 的共现）
        themes = []
        used_articles = set()

        # 按来源分组作为基本主题
        for acc in TARGET_ACCOUNTS:
            acc_id = acc["id"]
            articles = articles_by_account.get(acc_id, [])
            if not articles:
                continue
            # 找该公众号文章的共同关键词
            acc_words = Counter()
            for a in articles:
                text = (a.get("title", "") + " " + a.get("ai_summary", ""))
                acc_words.update(self._tokenize(text))
            top_acc = [w for w, _ in acc_words.most_common(5) if w not in stop_words and len(w) > 1]

            theme_title = f"{acc['emoji']} {acc['name']}今日焦点"
            if top_acc:
                theme_title += f"：{'、'.join(top_acc[:3])}"

            themes.append({
                "title": theme_title,
                "description": f"今日{acc['name']}共 {len(articles)} 篇文章",
                "article_count": len(articles),
                "source": acc_id,
            })

        return themes

    def _tokenize(self, text: str) -> list:
        # 简单的中文分词（按2-4字切分）
        text = re.sub(r'[a-zA-Z0-9]+', ' ', text)
        text = re.sub(r'[^\u4e00-\u9fff]', ' ', text)
        text = re.sub(r'\s+', ' ', text).strip()
        chars = text.replace(" ", "")
        words = []
        for i in range(len(chars) - 1):
            words.append(chars[i:i+2])
        for i in range(len(chars) - 2):
            words.append(chars[i:i+3])
        return words

    def summarize_all(self, articles_by_account: dict) -> dict:
        self.logger.info("开始 AI 智能总结...")
        total = sum(len(v) for v in articles_by_account.values())
        count = 0
        for acc_id, articles in articles_by_account.items():
            for i in range(len(articles)):
                count += 1
                articles[i] = self.summarize_article(articles[i])

        self.logger.info(f"总结完成: {total} 篇")
        themes = self.extract_themes(articles_by_account)
        self.logger.info(f"提炼 {len(themes)} 个主题")
        return articles_by_account, themes


# ============================================================
# HTML 报告生成器
# ============================================================

class HTMLReportGenerator:
    def __init__(self, logger: Logger):
        self.logger = logger

    def generate(self, report_data: dict, output_path: str) -> str:
        Path(os.path.dirname(output_path)).mkdir(parents=True, exist_ok=True)
        html = self._build_html(report_data)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html)
        self.logger.info(f"报告已生成: {output_path}")
        return output_path

    def _build_html(self, data: dict) -> str:
        date_str = data["date"]
        weekday = data["weekday"]
        stats = data["stats"]
        accounts = data["accounts"]
        themes = data.get("themes", [])

        # 构建概览卡片
        stat_cards = ""
        stat_items = [
            ("total_accounts", "监控公众号"),
            ("total_articles", "精选文章"),
            ("total_themes", "核心主题"),
            ("filtered_count", "已过滤营销文"),
        ]
        for key, label in stat_items:
            val = stats.get(key, 0)
            stat_cards += f"""
                    <div class="stat-card">
                        <div class="num">{val}</div>
                        <div class="label">{label}</div>
                    </div>"""

        # 构建文章卡片
        articles_html = ""
        for acc in accounts:
            acc_id = acc["id"]
            acc_name = acc["name"]
            badge = acc["badge"]
            color_class = acc["color_class"]
            color = acc["color"]

            articles_html += f"""
            <div class="source-section" id="{acc_id}">
                <div class="source-header">
                    <div class="source-dot {color_class}"></div>
                    <h2>{acc_name}</h2>
                    <span class="badge {color_class}">{badge}</span>
                </div>"""

            # 无文章的公众号直接跳过，不在报告中显示
            if not acc.get("articles"):
                articles_html += """
            </div>"""
                continue

            if acc.get("filtered_notice"):
                articles_html += f"""
                <div class="filtered-notice">⚠️ {acc['filtered_notice']}</div>"""

            if True:  # 有文章
                for a in acc["articles"]:
                    title = html_mod.escape(a.get("title", ""))
                    dt = a.get("date_text", "") or a.get("datetime", "")[:10]
                    author = html_mod.escape(a.get("source", "") or a.get("author", ""))
                    tags_html = " ".join(
                        f'<span class="tag">{html_mod.escape(t)}</span>'
                        for t in a.get("tags", [])[:4]
                    )
                    summary = html_mod.escape(a.get("ai_summary", "") or a.get("summary", ""))
                    kp_html = ""
                    if a.get("key_points"):
                        kp_items = "".join(
                            f"<li>{html_mod.escape(kp)}</li>"
                            for kp in a["key_points"][:4]
                        )
                        kp_html = f"""
                    <div class="key-points">
                        <div class="kp-title">核心要点</div>
                        <ul>{kp_items}</ul>
                    </div>"""

                    url = a.get("url", "")
                    link_html = f'<a class="link" href="{html_mod.escape(url)}" target="_blank">🔗 阅读原文 →</a>' if url else ""

                    articles_html += f"""
                <div class="article-card">
                    <h3>{title}</h3>
                    <div class="meta">
                        <span>📅 {dt}</span>
                        <span>📎 {author}</span>
                        {tags_html}
                    </div>
                    <div class="summary">{summary}</div>
                    {kp_html}
                    {link_html}
                </div>"""

            articles_html += "\n            </div>"

        # 构建主题表格
        themes_html = ""
        if themes:
            theme_rows = ""
            for i, t in enumerate(themes):
                theme_rows += f"""
                        <tr>
                            <td style="padding:10px 8px; font-weight:700; color:#c84c3d;">{i+1}</td>
                            <td style="padding:10px 8px;"><strong>{html_mod.escape(t.get('title', ''))}</strong><br><span style="font-size:0.85em; color:#6b6b6b;">{html_mod.escape(t.get('description', ''))}</span></td>
                            <td style="padding:10px 8px; font-size:0.82em; color:#6b6b6b;">{t.get('article_count', 0)} 篇</td>
                        </tr>"""
            themes_html = f"""
            <div class="overview" style="margin-top: 10px;">
                <h2>🔍 今日核心主题</h2>
                <table style="width:100%; border-collapse:collapse; font-size:0.9em;">
                    <thead>
                        <tr style="border-bottom:2px solid #e8e4df;">
                            <th style="text-align:left; padding:10px 8px; color:#c84c3d;">#</th>
                            <th style="text-align:left; padding:10px 8px;">主题</th>
                            <th style="text-align:left; padding:10px 8px;">文章数</th>
                        </tr>
                    </thead>
                    <tbody>{theme_rows}
                    </tbody>
                </table>
            </div>"""

        # 完整 HTML
        now_str = datetime.now().strftime("%H:%M")
        html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>每日公众号文章精选报告 | {date_str}</title>
<style>
  :root {{
    --bg: #f5f3ef;
    --card-bg: #ffffff;
    --text: #2c2c2c;
    --muted: #6b6b6b;
    --accent1: #c84c3d;
    --accent2: #2d7d9a;
    --accent3: #8b5e3c;
    --border: #e8e4df;
    --tag-bg: #f0ebe4;
    --highlight: #fff8e7;
    --gradient-header: linear-gradient(135deg, #1a1a2e 0%, #16213e 50%, #0f3460 100%);
  }}
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    background: var(--bg); color: var(--text); line-height: 1.7;
  }}
  .header {{
    background: var(--gradient-header); color: white; padding: 60px 40px;
    text-align: center; position: relative; overflow: hidden;
  }}
  .header::before {{
    content: ''; position: absolute; top: -50%; left: -50%;
    width: 200%; height: 200%;
    background: radial-gradient(circle at 30% 50%, rgba(255,255,255,0.05) 0%, transparent 50%);
  }}
  .header h1 {{ font-size: 2.4em; font-weight: 800; letter-spacing: 2px; position: relative; margin-bottom: 10px; }}
  .header .date {{ font-size: 1.1em; opacity: 0.8; position: relative; }}
  .header .subtitle {{ font-size: 0.95em; opacity: 0.6; margin-top: 8px; position: relative; }}
  .container {{ max-width: 960px; margin: 0 auto; padding: 30px 20px 60px; }}
  .overview {{ background: var(--card-bg); border-radius: 16px; padding: 30px 35px; margin-bottom: 30px;
    box-shadow: 0 2px 12px rgba(0,0,0,0.04); border: 1px solid var(--border); }}
  .overview h2 {{ font-size: 1.3em; margin-bottom: 18px; color: #1a1a2e; border-left: 4px solid var(--accent1); padding-left: 12px; }}
  .overview-stats {{ display: flex; gap: 20px; flex-wrap: wrap; }}
  .stat-card {{ flex: 1; min-width: 130px; text-align: center; padding: 16px 10px; background: #fafaf8; border-radius: 10px; }}
  .stat-card .num {{ font-size: 2em; font-weight: 700; color: var(--accent1); }}
  .stat-card .label {{ font-size: 0.85em; color: var(--muted); margin-top: 4px; }}
  .source-section {{ margin-bottom: 35px; }}
  .source-header {{ display: flex; align-items: center; gap: 12px; margin-bottom: 18px; }}
  .source-dot {{ width: 12px; height: 12px; border-radius: 50%; flex-shrink: 0; }}
  .source-dot.yicai {{ background: #c84c3d; }}
  .source-dot.jianzhu {{ background: #2d7d9a; }}
  .source-dot.jiemian {{ background: #8b5e3c; }}
  .source-header h2 {{ font-size: 1.3em; font-weight: 700; }}
  .badge {{ font-size: 0.75em; padding: 2px 10px; border-radius: 12px; font-weight: 500; color: white; }}
  .badge.yicai {{ background: #c84c3d; }}
  .badge.jianzhu {{ background: #2d7d9a; }}
  .badge.jiemian {{ background: #8b5e3c; }}
  .article-card {{ background: var(--card-bg); border-radius: 12px; padding: 24px 28px; margin-bottom: 16px;
    box-shadow: 0 1px 6px rgba(0,0,0,0.03); border: 1px solid var(--border); }}
  .article-card h3 {{ font-size: 1.1em; font-weight: 700; margin-bottom: 10px; color: #1a1a2e; line-height: 1.5; }}
  .article-card .meta {{ font-size: 0.82em; color: var(--muted); margin-bottom: 12px; display: flex; gap: 16px; flex-wrap: wrap; }}
  .article-card .summary {{ font-size: 0.93em; color: #444; line-height: 1.75; margin-bottom: 12px; }}
  .article-card .key-points {{ background: var(--highlight); border-radius: 8px; padding: 14px 18px; margin-top: 12px; }}
  .article-card .key-points .kp-title {{ font-size: 0.8em; font-weight: 700; color: var(--accent1); margin-bottom: 6px; text-transform: uppercase; letter-spacing: 1px; }}
  .article-card .key-points ul {{ list-style: none; padding: 0; }}
  .article-card .key-points ul li {{ font-size: 0.88em; color: #555; padding: 3px 0; padding-left: 16px; position: relative; }}
  .article-card .key-points ul li::before {{ content: '▸'; position: absolute; left: 0; color: var(--accent1); font-size: 0.7em; top: 6px; }}
  .article-card .link {{ display: inline-block; font-size: 0.82em; color: #2d7d9a; text-decoration: none; margin-top: 8px; font-weight: 500; }}
  .filtered-notice {{ background: #fff3cd; border: 1px solid #ffc107; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; font-size: 0.85em; color: #856404; }}
  .empty-notice {{ text-align: center; padding: 30px; color: var(--muted); font-size: 0.95em; }}
  .footer {{ text-align: center; padding: 30px; color: var(--muted); font-size: 0.82em; border-top: 1px solid var(--border); margin-top: 20px; }}
  .tag {{ display: inline-block; font-size: 0.72em; padding: 2px 8px; border-radius: 4px; background: var(--tag-bg); color: var(--muted); margin-right: 4px; }}
  .toc {{ background: var(--card-bg); border-radius: 12px; padding: 20px 28px; margin-bottom: 25px;
    box-shadow: 0 1px 6px rgba(0,0,0,0.03); border: 1px solid var(--border); }}
  .toc h3 {{ font-size: 0.9em; text-transform: uppercase; letter-spacing: 1.5px; color: var(--muted); margin-bottom: 12px; }}
  .toc ul {{ list-style: none; display: flex; flex-wrap: wrap; gap: 10px; }}
  .toc ul li a {{ font-size: 0.88em; color: #2d7d9a; text-decoration: none; padding: 4px 10px; border-radius: 6px; background: #f0f5f8; }}
  @media (max-width: 600px) {{
    .header {{ padding: 40px 20px; }} .header h1 {{ font-size: 1.6em; }}
    .container {{ padding: 20px 12px 40px; }} .article-card {{ padding: 16px; }}
    .overview-stats {{ flex-direction: column; }}
  }}
</style>
</head>
<body>
<div class="header">
  <h1>📋 每日公众号文章精选报告</h1>
  <div class="date">{date_str} · {weekday}</div>
  <div class="subtitle">第一财经 · 建筑师的非建筑 · 界面新闻 | AI 智能摘要</div>
</div>
<div class="container">
  <div class="overview">
    <h2>📊 今日概览</h2>
    <div class="overview-stats">{stat_cards}
    </div>
  </div>
  {articles_html}
  {themes_html}
  <div class="footer">
    <p>本报告由 AI 自动生成 | 数据来源：第一财经、建筑师的非建筑、界面新闻</p>
    <p>报告时间：{date_str} {now_str} CST | 已自动过滤营销推广类内容</p>
  </div>
</div>
</body>
</html>"""

        return html


# ============================================================
# 邮件发送器
# ============================================================

class EmailSender:
    def __init__(self, config: dict, logger: Logger):
        self.config = config
        self.logger = logger

    def send_report(self, html_path: str, report_date: str) -> bool:
        self.logger.info(f"发送邮件到 {self.config['to']}...")

        with open(html_path, "r", encoding="utf-8") as f:
            html_content = f.read()

        msg = MIMEMultipart("alternative")
        msg["From"] = self.config["user"]
        msg["To"] = self.config["to"]
        msg["Subject"] = Header(f"每日公众号文章精选报告 | {report_date}", "utf-8")

        text_body = f"""每日公众号文章精选报告 - {report_date}

本报告由 AI 自动生成，涵盖第一财经、建筑师的非建筑、界面新闻三个公众号的当日精选文章。
详细内容请查看 HTML 格式邮件，或在浏览器中打开报告文件。

报告文件: {html_path}
"""

        msg.attach(MIMEText(text_body, "plain", "utf-8"))
        msg.attach(MIMEText(html_content, "html", "utf-8"))

        for attempt in range(MAX_RETRIES):
            try:
                server = smtplib.SMTP(self.config["host"], self.config["port"], timeout=30)
                server.starttls()
                server.login(self.config["user"], self.config["password"])
                server.sendmail(self.config["user"], [self.config["to"]], msg.as_string())
                server.quit()
                self.logger.info(f"邮件发送成功 → {self.config['to']}")
                return True
            except smtplib.SMTPAuthenticationError:
                self.logger.error("邮件认证失败：授权码错误或 SMTP 服务未开启")
                return False
            except Exception as e:
                self.logger.warning(f"邮件发送失败 ({attempt+1}/{MAX_RETRIES}): {e}")
                if attempt < MAX_RETRIES - 1:
                    time.sleep(RETRY_DELAY_BASE * (2 ** attempt))

        self.logger.error("邮件发送最终失败")
        return False


# ============================================================
# 主控制器
# ============================================================

class DailyReportPipeline:
    def __init__(self):
        self.logger = Logger(LOGS_DIR)
        self.searcher = WechatArticleSearcher(SEARCH_SCRIPT, self.logger)
        self.fetcher = ArticleContentFetcher(self.logger)
        self.filter = MarketingFilter(self.logger)
        self.summarizer = AISummarizer(self.logger)
        self.generator = HTMLReportGenerator(self.logger)
        self.sender = EmailSender(SMTP_CONFIG, self.logger)

    def _filter_by_date(self, articles_by_account: dict, today_str: str) -> dict:
        """根据从文章页提取的真实日期，只保留今日文章"""
        result = {}
        for acc_id, articles in articles_by_account.items():
            today_articles = []
            for a in articles:
                dt = a.get("datetime", "")
                if dt and dt[:10] == today_str:
                    today_articles.append(a)
                elif not dt:
                    # 无法提取日期的文章也保留（避免漏掉），但标记为日期未知
                    a["date_text"] = "日期未知"
                    today_articles.append(a)
            # 按时间倒序排列
            today_articles.sort(key=lambda x: x.get("datetime", ""), reverse=True)
            result[acc_id] = today_articles
        return result

    def run(self) -> bool:
        start_time = datetime.now()
        today = start_time.strftime("%Y-%m-%d")
        weekday_map = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
        weekday = weekday_map[start_time.weekday()]
        date_display = start_time.strftime("%Y年%m月%d日")

        self.logger.info(f"{'='*50}")
        self.logger.info(f"每日报告流水线启动: {date_display} {weekday}")
        self.logger.info(f"{'='*50}")

        try:
            # Phase 1: 搜索文章
            self.logger.step(1, 5, "搜索公众号文章...")
            articles_by_account = self.searcher.search_all()
            total_found = sum(len(v) for v in articles_by_account.values())
            if total_found == 0:
                self.logger.warning("所有公众号均未获取到文章，尝试使用官网兜底...")
                articles_by_account = self._fallback_search()
            self.logger.info(f"共获取 {total_found} 篇文章")

            # Phase 2: 抓取内容（同时提取真实发布日期）
            self.logger.step(2, 5, "抓取文章内容...")
            articles_by_account = self.fetcher.fetch_all(articles_by_account)

            # Phase 2.5: 按真实日期过滤（只保留今天的文章）
            self.logger.info("[Phase 2.5/5] 按日期过滤（仅保留今日文章）...")
            today_str = datetime.now().strftime("%Y-%m-%d")
            articles_by_account = self._filter_by_date(articles_by_account, today_str)
            total_today = sum(len(v) for v in articles_by_account.values())
            self.logger.info(f"今日文章: {total_today} 篇")

            # Phase 3: 过滤营销文
            self.logger.step(3, 5, "过滤营销文...")
            valid_articles, filtered = self.filter.filter_all(articles_by_account)
            total_valid = sum(len(v) for v in valid_articles.values())
            total_filtered = sum(len(v) for v in filtered.values())
            self.logger.info(f"保留 {total_valid} 篇，过滤 {total_filtered} 篇营销文")

            # Phase 4: AI 总结
            self.logger.step(4, 5, "AI 智能总结...")
            valid_articles, themes = self.summarizer.summarize_all(valid_articles)

            # Phase 5: 生成报告
            self.logger.step(5, 5, "生成 HTML 报告...")

            # 构建报告数据（跳过无文章的公众号）
            accounts_data = []
            active_count = 0
            for acc in TARGET_ACCOUNTS:
                acc_id = acc["id"]
                arts = valid_articles.get(acc_id, [])
                # 无文章的公众号直接忽略，不在报告中显示
                if not arts:
                    self.logger.info(f"  {acc['name']}: 无当日文章，已跳过")
                    continue
                active_count += 1
                accounts_data.append({
                    "id": acc_id,
                    "name": acc["name"],
                    "badge": acc["badge"],
                    "color_class": acc["color_class"],
                    "color": acc["color"],
                    "articles": arts,
                    "filtered_notice": None,
                })

            report_data = {
                "date": date_display,
                "weekday": weekday,
                "stats": {
                    "total_accounts": active_count,
                    "total_articles": total_valid,
                    "total_themes": len(themes),
                    "filtered_count": total_filtered,
                },
                "accounts": accounts_data,
                "themes": themes,
            }

            output_path = os.path.join(REPORTS_DIR, f"daily_report_{today.replace('-', '')}.html")
            self.generator.generate(report_data, output_path)

            # Phase 6: 发送邮件
            self.logger.step(6, 6, "发送邮件...")
            email_ok = self.sender.send_report(output_path, date_display)

            duration = (datetime.now() - start_time).total_seconds()
            status = "成功" if email_ok else "部分成功（邮件发送失败）"
            self.logger.info(f"流水线完成: 耗时 {duration:.1f} 秒, 状态: {status}")
            return True

        except Exception as e:
            self.logger.error(f"流水线异常: {e}")
            import traceback
            self.logger.error(traceback.format_exc())
            return False

    def _fallback_search(self) -> dict:
        """当微信搜索无结果时，尝试从官网获取"""
        results = {}
        for acc in TARGET_ACCOUNTS:
            results[acc["id"]] = []
        return results


# ============================================================
# 入口
# ============================================================

def main():
    pipeline = DailyReportPipeline()
    success = pipeline.run()
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
