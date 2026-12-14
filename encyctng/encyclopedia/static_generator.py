"""
I put the shotgun in an Adidas bag and padded it out with four pairs of tennis socks, not my style at all, but that was what I was aiming for: If they think you're crude, go technical; if they think you're technical, go crude. I'm a very technical boy. So I decided to get as crude as possible. These days, though, you have to be pretty technical before you can even aspire to crudeness. I'd had to turn both those twelve-gauge shells from brass stock, on the lathe, and then load then myself; I'd had to dig up an old microfiche with instructions for hand-loading cartridges; I'd had to build a lever-action press to seat the primers―all very tricky. But I knew they'd work.
--Johnny Mnemonic
"""


from datetime import datetime,timedelta
from http import HTTPStatus
import json
from pathlib import Path

import httpx2

from encyclopedia import views
from info.models import SitePage

STATIC_DOMAIN = 'http://encyctng.local'
STATIC_BASE = Path('/tmp/encyctng/static/')
PAGE_SIZE = 30
TIMEOUT = 10.0

SITEPAGES = [
    'about',
    'history',
    'timeline',
    'terminology',
]


def homepage():
    download_page('/')

def sitepages(backoff=0):
    start = datetime.now()
    #slugs = [page.slug for page in SitePage.objects.live()]
    slugs = SITEPAGES
    for slug in slugs:
        slug = f"{slug}/"
        download_page(slug)
    print(f"{datetime.now() - start}")


TOPIC_TAGS = views.tags_collections_topics([])
TOPIC_TAGS[0]['url'] = '/articles-topic/all/'

def topics(topic_tags=TOPIC_TAGS, backoff=0):
    """
    TODO symlink articles-topic/ -> articles-topic/all/
    """
    start = datetime.now()
    #download_page('/articles-topic/all/')
    for topic in topic_tags:
        url_path = topic['url']
        download_page(url_path)
        topic_pages(topic)
    print(f"{datetime.now() - start}")

def topic_pages(topic, backoff=0):
    paginator = views._articles_topic_query(topic['id'], page_size=PAGE_SIZE)
    for page in range(1, paginator.num_pages+1):
        url_path = f"{topic['url']}/page{page}/".replace('//', '/')
        download_page(url_path)


def titles():
    """
    TODO symlink articles-az/ -> articles-az/all/
    """
    start = datetime.now()
    download_page('/articles-az/all/')
    titles_pages('', backoff=0)
    initial = '1-10'
    titles_pages(initial, backoff=0)
    download_page(f"/articles-az/{initial}/")
    for initial in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ':
        download_page(f"/articles-az/{initial}/")
        titles_pages(initial, backoff=0)
    print(f"{datetime.now() - start}")

def titles_pages(initial='', backoff=0):
    paginator = views._articles_az_query(initial, page_size=PAGE_SIZE)
    if not initial:
        initial = 'all'
    for page in range(1, paginator.num_pages+1):
        url_path = f"/articles-az/{initial}/page{page}/"
        download_page(url_path)


def article_pages(offset=0, limit=10_000):
    start = datetime.now()
    articles = views.articles_base_query()
    num = len(articles)
    rendered = 0
    for n,article in enumerate(articles):
        if n < offset:
            continue
        if rendered > limit:
            continue
        download_page(article.slug, num=num, n=n)
        rendered += 1
    print(f"{datetime.now() - start} rendered {rendered} pages")


def download_page(url_path, timeout=TIMEOUT, num=None, n=None):
    """Get specified URL path from domain and save to filesystem
    """
    # remove initial slash or Path will not append to STATIC_BASE
    if url_path[0] == '/':
        url_path = url_path[1:]
    url = f"{STATIC_DOMAIN}/{url_path}"
    download_path = STATIC_BASE / url_path / 'index.html'
    download_dir = download_path.parent
    if num and n:
        print(f"{n}/{num} {url=}")
    else:
        print(f"{url=}")
    #print(f"{download_dir=}")
    #print(f"{download_path=}")
    r = httpx2.get(url, follow_redirects=True, timeout=timeout)
    #print(f"{r.status_code=}")
    status = HTTPStatus(r.status_code)
    if status.is_success or status.is_redirection:
        html = r.text
        download_dir.mkdir(parents=True, exist_ok=True)
        with download_path.open('w') as f:
            f.write(html)
    else:
        print(f"{r.status_code} {r.reason_phrase}")


def api_index():
    download_json('api/1.0/', 'api/1.0/index.json')

def api_docs():
    download_json('api/1.0/docs/', 'api/1.0/docs/index.json')

def api_articles():
    download_json('api/1.0/articles/', 'api/1.0/articles/index.json')

def api_topics():
    path = download_json('api/1.0/topics/', 'api/1.0/topics/index.json')
    with path.open('r') as f:
        items = json.loads(f.read())
    for item in items:
        url_path = item['url'].replace(STATIC_DOMAIN, '')[1:]
        file_path = f"{url_path}.json"
        download_json(url_path, file_path)

def api_authors():
    path = download_json('api/1.0/authors/', 'api/1.0/authors/index.json')
    with path.open('r') as f:
        items = json.loads(f.read())
    for item in items:
        url_path = item['url'].replace(STATIC_DOMAIN, '')[1:]
        file_path = f"{url_path}.json"
        download_json(url_path, file_path)


def download_json(url_path, file_path, timeout=TIMEOUT, num=None, n=None):
    """Get specified URL path from domain and save to filesystem
    """
    print(f"{url_path=}")
    # remove initial slash or Path will not append to STATIC_BASE
    if url_path[0] == '/':
        url_path = url_path[1:]
    url = f"{STATIC_DOMAIN}/{url_path}"
    download_path = Path(STATIC_BASE) / file_path
    download_dir = download_path.parent
    #print(f"{download_dir=}")
    #print(f"{download_path=}")
    if num and n:
        print(f"{n}/{num} {url=}")
    else:
        print(f"{url=}")
    r = httpx2.get(url, follow_redirects=True, timeout=timeout)
    #print(f"{r.status_code=}")
    status = HTTPStatus(r.status_code)
    if status.is_success or status.is_redirection:
        html = r.text
        download_dir.mkdir(parents=True, exist_ok=True)
        with download_path.open('w') as f:
            f.write(html)
    else:
        print(f"{r.status_code} {r.reason_phrase}")
    return download_path
