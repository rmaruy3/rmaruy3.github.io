"""
update_tweets.py — Xのアーカイブ（zip）から、サイトのツイートアーカイブを更新する

使い方（リポジトリのルートで）:
  python scripts/update_tweets.py path/to/twitter-YYYY-MM-DD-xxxx.zip
  python scripts/update_tweets.py path/to/twitter-....zip --dry-run   # 書き込まずに件数だけ確認

方針:
  - 対象は自分の投稿のみ。RTは除く。リプライと引用は含める。画像は載せない。
  - zipから読むのは data/tweets.js と data/note-tweet.js（分割時は -partN も）だけ。DMなどは開かない。
  - 投稿後に編集したツイートは、最終版だけを載せる（掲載済みの古い版は外す）。
  - 長文投稿は全文を載せる（data/note-tweet.js から補う。掲載済みの分も差し替える）。
  - それ以外の掲載済みツイートは変更も削除もしない。
    （アーカイブから消えている掲載済みツイートは、一覧を表示するだけ）
  - t.co は展開後のURLに置き換える。日付はUTC。

更新するファイル: tweets.json / tweets_meta.json / tweets/index.html / tweets/<年>/index.html
"""

import html
import json
import re
import sys
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USER = 'rmaruy'


def read(path):
    return path.read_text(encoding='utf-8')


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)


def load_part(z, base, key):
    out = []
    for name in z.namelist():
        if re.fullmatch(rf'data/{base}(-part\d+)?\.js', name):
            s = z.read(name).decode('utf-8')
            out += [x[key] for x in json.loads(s[s.index('=') + 1:])]
    return out


def load_archive(zip_path):
    with zipfile.ZipFile(zip_path) as z:
        tweets = load_part(z, 'tweets', 'tweet')
        notes = load_part(z, 'note-tweet', 'noteTweet')
    if not tweets:
        sys.exit('zipの中に data/tweets.js が見つかりません')
    attach_notes(tweets, notes)
    return tweets


def created(t):
    return datetime.strptime(t['created_at'], '%a %b %d %H:%M:%S +0000 %Y')


MENTIONS = re.compile(r'^(?:@\w+\s+)+')


def squash(text):
    return re.sub(r'\s+', '', re.sub(r'https?://\S+', '', html.unescape(text)))


def attach_notes(tweets, notes):
    """長文投稿の全文を、対応するツイートに t['note'] として付ける。
    全文データにはツイートIDが無いので、投稿時刻と書き出しの一致で対応を決める。"""
    by_time = {}
    for t in tweets:
        by_time.setdefault(created(t), []).append(t)
    for n in notes:
        at = datetime.strptime(n['createdAt'], '%Y-%m-%dT%H:%M:%S.%fZ').replace(microsecond=0)
        full = squash(MENTIONS.sub('', n['core']['text']))
        hits = [t for d in (0, -1, 1) for t in by_time.get(at + timedelta(seconds=d), [])
                if full.startswith(squash(MENTIONS.sub('', t['full_text'])).rstrip('…')[:15])]
        if len(hits) == 1:
            hits[0]['note'] = n
        else:
            print(f'  対応するツイートを特定できない長文データ: {n["createdAt"]} {n["core"]["text"][:30]!r}')


def full_content(t):
    """長文投稿の全文。返信の宛先と、末尾の引用・画像リンクは tweets.js 側から補う。"""
    core = t['note']['core']
    text = html.escape(core['text'], quote=False)
    m = MENTIONS.match(t['full_text'])
    if t.get('in_reply_to_user_id_str') and m and not text.startswith(m.group().split()[0]):
        text = m.group() + text
    for u in core.get('urls', []):
        text = text.replace(u['shortUrl'], u['expandedUrl'])
    ents = t.get('entities', {})
    tail = re.search(r'(?:\s*https?://t\.co/\w+)+\s*$', t['full_text'])
    for link in re.findall(r'https?://t\.co/\w+', tail.group()) if tail else []:
        url = next((u['expanded_url'] for u in ents.get('urls', []) if u['url'] == link), link)
        if url.endswith('/status/' + t['id_str']) or url in text or any(u['shortUrl'] == link for u in core.get('urls', [])):
            continue
        text = text.rstrip() + ' ' + url
    return text


def tweet_id(entry):
    return entry['url'].split('#tweet-')[1]


def superseded_ids(tweets):
    """Xの編集機能で直された投稿の、最終版より前の版のID"""
    ids = set()
    for t in tweets:
        info = t.get('edit_info', {})
        versions = info.get('edit', {}).get('editControlInitial', {}).get('editTweetIds', [])
        ids.update(sorted(versions, key=int)[:-1])
    return ids


def make_title(content, raw):
    s = re.sub(r'\s+', ' ', re.sub(r'https?://\S+', '', content)).strip()
    if not s:  # URLだけの投稿
        return raw[:60]
    return s[:60] + '...' if len(s) > 60 else s


def make_entry(t):
    raw = content = t['full_text']
    for u in t.get('entities', {}).get('urls', []):
        content = content.replace(u['url'], u['expanded_url'])
    if 'note' in t:
        content = full_content(t)
    dt = created(t)
    i = t['id_str']
    return {
        'title': make_title(content, raw),
        'url': f'/tweets/{dt.year}/#tweet-{i}',
        'x_url': f'https://x.com/{USER}/status/{i}',
        'date': dt.strftime('%Y-%m-%d'),
        'date_ja': dt.strftime('%Y/%m/%d'),
        'content': content,
        'collection': 'tweet',
    }


def render_item(e):
    # 本文は &amp; などがエスケープ済みのことがあるので、一度戻してから掛け直す
    # （tweets.json 側は検索ページがHTMLとして差し込むため、エスケープ済みのままにしておく）
    text = html.escape(html.unescape(e['content']), quote=False).replace('"', '&quot;')
    text = re.sub(r'(https?://[^\s<]+)', r'<a href="\1" target="_blank" rel="noopener">\1</a>', text)
    text = text.replace('\n', '<br>')
    return (f'<div class="tweet-item" id="tweet-{tweet_id(e)}"><span class="tweet-date">{e["date_ja"]}</span>'
            f'<div class="tweet-body"><div class="tweet-text">{text}</div>'
            f'<a class="tweet-link" href="{e["x_url"]}" target="_blank" rel="noopener">X &#8599;</a></div></div>')


def render_months(entries):
    out, month = [], None
    for e in entries:
        m = int(e['date'][5:7])
        if m != month:
            if month is not None:
                out.append('</div>\n')
            out.append(f'<div class="month-group"><div class="month-label">{m}月</div>')
            month = m
        out.append(render_item(e) + '\n')
    return ''.join(out) + '</div>\n'


def render_nav(year, years):
    def link(y, label):
        return f'<a href="/tweets/{y}/"><span>{label}</span></a>' if y in years else '<span></span>'
    prev, nxt = str(int(year) - 1), str(int(year) + 1)
    return ('<div class="year-nav">' + link(prev, f'&#8592; {prev}年')
            + link(nxt, f'{nxt}年 &#8594;') + '</div>')


def sub1(pattern, repl, s):
    s, n = re.subn(pattern, lambda _: repl, s, flags=re.S)
    if n != 1:
        sys.exit(f'ページの構造が想定と違います（{n}か所一致）: {pattern}')
    return s


def render_year(template, template_year, year, entries, years):
    s = template.replace(f'{template_year}年 - Twitter', f'{year}年 - Twitter')
    s = s.replace(f'（{template_year}年、RT除く）', f'（{year}年、RT除く）')
    s = s.replace(f'/tweets/{template_year}/">\n  <link rel="icon"', f'/tweets/{year}/">\n  <link rel="icon"')
    s = sub1(r'<h1>.*?</h1>', f'<h1>{year}年</h1>', s)
    s = sub1(r'<p class="meta-bar">.*?</p>', f'<p class="meta-bar">{len(entries)} ツイート（RT除く）</p>', s)
    s = sub1(r'<div class="year-nav">.*?</div>', render_nav(year, years), s)
    return sub1(r'<div class="month-group">.*</div>\n(?=\n  <footer>)', render_months(entries), s)


def render_index(s, entries, counts):
    y, m = entries[0]['date'][:4], entries[0]['date'][5:7]
    s = sub1(r'<p class="subtitle">.*?</p>',
             f'<p class="subtitle">{len(entries)} ツイート（RT除く）｜最新データ: {y}年{m}月まで</p>', s)
    items = '\n'.join(
        f'<li><a href="/tweets/{y}/"><span class="t">{y}</span><span class="dots"></span>'
        f'<span class="r">{counts[y]} ツイート</span></a></li>' for y in sorted(counts, reverse=True))
    return sub1(r'(?<=aria-label="年別">\n).*?(?=\n  </ul>)', items, s)


def main():
    args = [a for a in sys.argv[1:] if a != '--dry-run']
    dry = '--dry-run' in sys.argv
    if len(args) != 1:
        sys.exit(__doc__)

    archive = load_archive(args[0])
    old = json.loads(read(ROOT / 'tweets.json'))
    known = {tweet_id(e) for e in old}
    by_id = {t['id_str']: t for t in archive}
    skip = superseded_ids(archive)

    new = [make_entry(t) for t in archive
           if t['id_str'] not in known and t['id_str'] not in skip and not t['full_text'].startswith('RT @')]
    new.sort(key=lambda e: int(tweet_id(e)), reverse=True)

    kept, dropped, expanded = [], 0, 0
    for e in old:
        t = by_id.get(tweet_id(e))
        if tweet_id(e) in skip:
            dropped += 1
            continue
        if t is None:
            print(f'  アーカイブに無い掲載済みツイート（残しています）: {e["x_url"]}')
        elif 'note' in t:
            full = make_entry(t)
            expanded += full != e
            e = full
        kept.append(e)

    entries = sorted(new + kept, key=lambda e: e['date'], reverse=True)  # 安定ソート。掲載済みの並びは変えない
    counts = Counter(e['date'][:4] for e in entries)
    print(f'追加 {len(new)} 件、編集前の版の除外 {dropped} 件、全文への差し替え {expanded} 件'
          f'（{len(old)} → {len(entries)} 件）')
    if new:
        print(f'  追加分の期間: {new[-1]["date"]} 〜 {new[0]["date"]}')

    pages = {}
    existing = max(y for y in counts if (ROOT / 'tweets' / y / 'index.html').exists())
    for y in counts:
        path = ROOT / 'tweets' / y / 'index.html'
        src = y if path.exists() else existing  # 新しい年は直近の年のページを雛形にする
        template = read(ROOT / 'tweets' / src / 'index.html')
        page = render_year(template, src, y, [e for e in entries if e['date'][:4] == y], counts)
        if src != y or page != template:
            pages[y] = page
    if dry or (entries == old and not pages):
        print('変更するページ:', ', '.join(sorted(pages)) or 'なし')
        return

    index = render_index(read(ROOT / 'tweets' / 'index.html'), entries, counts)

    for y, s in pages.items():
        write(ROOT / 'tweets' / y / 'index.html', s)
    write(ROOT / 'tweets' / 'index.html', index)
    write(ROOT / 'tweets.json', json.dumps(entries, ensure_ascii=False, separators=(',', ':')))
    write(ROOT / 'tweets_meta.json', json.dumps({
        'updated': date.today().isoformat(), 'tweet_count': len(entries),
        'latest': entries[0]['date'], 'oldest': entries[-1]['date'],
    }, indent=2))
    print('更新したページ:', ', '.join(sorted(pages)))


if __name__ == '__main__':
    main()
