from flask import Flask, render_template, request, jsonify, redirect, url_for, flash
import requests
from bs4 import BeautifulSoup
import sqlite3
from datetime import datetime
import re
from urllib.parse import urljoin, urlparse
import json
import xml.etree.ElementTree as ET
from dateutil import parser as date_parser

app = Flask(__name__)
app.secret_key = 'your-secret-key-change-this'

# Database initialization
def init_db():
    conn = sqlite3.connect('app.db')
    cursor = conn.cursor()
    
    # Create RSS feeds table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS rss_feeds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            url TEXT NOT NULL UNIQUE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    # Create RSS entries table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS rss_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            feed_id INTEGER,
            title TEXT,
            link TEXT,
            description TEXT,
            published TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (feed_id) REFERENCES rss_feeds (id)
        )
    ''')
    
    # Create scraped data table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS scraped_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT NOT NULL,
            title TEXT,
            content TEXT,
            scraped_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    conn.commit()
    conn.close()

# Web scraping functions
class WebScraper:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
        })
    
    def scrape_url(self, url):
        try:
            response = self.session.get(url, timeout=10)
            response.raise_for_status()
            
            soup = BeautifulSoup(response.content, 'html.parser')
            
            # Extract title
            title = soup.find('title')
            title = title.get_text().strip() if title else 'No title found'
            
            # Remove script and style elements
            for script in soup(["script", "style"]):
                script.decompose()
            
            # Extract main content
            content_selectors = [
                'article', 'main', '.content', '#content', 
                '.post-content', '.entry-content', '.article-content'
            ]
            
            content = None
            for selector in content_selectors:
                content_elem = soup.select_one(selector)
                if content_elem:
                    content = content_elem.get_text(separator='\n', strip=True)
                    break
            
            if not content:
                # Fallback to body content
                body = soup.find('body')
                if body:
                    content = body.get_text(separator='\n', strip=True)
                else:
                    content = soup.get_text(separator='\n', strip=True)
            
            # Clean up content
            content = re.sub(r'\n\s*\n', '\n\n', content)
            content = content[:5000]  # Limit content length
            
            return {
                'url': url,
                'title': title,
                'content': content,
                'status': 'success'
            }
            
        except requests.exceptions.RequestException as e:
            return {
                'url': url,
                'error': f'Request failed: {str(e)}',
                'status': 'error'
            }
        except Exception as e:
            return {
                'url': url,
                'error': f'Parsing failed: {str(e)}',
                'status': 'error'
            }
    
    def save_scraped_data(self, data):
        if data['status'] == 'success':
            conn = sqlite3.connect('app.db')
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO scraped_data (url, title, content)
                VALUES (?, ?, ?)
            ''', (data['url'], data['title'], data['content']))
            conn.commit()
            conn.close()

# RSS functions
class RSSManager:
    def parse_rss_feed(self, url):
        """Custom RSS parser to replace feedparser"""
        try:
            response = requests.get(url, timeout=10)
            response.raise_for_status()
            
            # Parse XML
            root = ET.fromstring(response.content)
            
            # Handle different RSS formats
            entries = []
            
            # RSS 2.0 format
            items = root.findall('.//item')
            if not items:
                # Atom format
                items = root.findall('.//{http://www.w3.org/2005/Atom}entry')
                
            for item in items[:20]:  # Limit to 20 entries
                if item.tag == 'item':  # RSS 2.0
                    title_elem = item.find('title')
                    link_elem = item.find('link')
                    desc_elem = item.find('description')
                    pub_elem = item.find('pubDate')
                    
                    title = title_elem.text if title_elem is not None else 'No title'
                    link = link_elem.text if link_elem is not None else ''
                    description = desc_elem.text if desc_elem is not None else ''
                    
                    published = None
                    if pub_elem is not None and pub_elem.text:
                        try:
                            published = date_parser.parse(pub_elem.text)
                        except:
                            published = None
                            
                else:  # Atom format
                    title_elem = item.find('.//{http://www.w3.org/2005/Atom}title')
                    link_elem = item.find('.//{http://www.w3.org/2005/Atom}link')
                    desc_elem = item.find('.//{http://www.w3.org/2005/Atom}summary')
                    pub_elem = item.find('.//{http://www.w3.org/2005/Atom}published')
                    
                    title = title_elem.text if title_elem is not None else 'No title'
                    link = link_elem.get('href') if link_elem is not None else ''
                    description = desc_elem.text if desc_elem is not None else ''
                    
                    published = None
                    if pub_elem is not None and pub_elem.text:
                        try:
                            published = date_parser.parse(pub_elem.text)
                        except:
                            published = None
                
                entries.append({
                    'title': title,
                    'link': link,
                    'description': description,
                    'published': published
                })
            
            return {'entries': entries, 'valid': True}
            
        except Exception as e:
            return {'entries': [], 'valid': False, 'error': str(e)}
    
    def add_feed(self, name, url):
        try:
            # Validate RSS feed
            feed_data = self.parse_rss_feed(url)
            if not feed_data['valid']:
                return {'status': 'error', 'message': f'Invalid RSS feed URL: {feed_data.get("error", "Unknown error")}'}
            
            conn = sqlite3.connect('app.db')
            cursor = conn.cursor()
            
            try:
                cursor.execute('INSERT INTO rss_feeds (name, url) VALUES (?, ?)', (name, url))
                feed_id = cursor.lastrowid
                conn.commit()
                
                # Fetch initial entries
                self.update_feed_entries(feed_id, url)
                
                conn.close()
                return {'status': 'success', 'message': 'RSS feed added successfully'}
            except sqlite3.IntegrityError:
                conn.close()
                return {'status': 'error', 'message': 'RSS feed URL already exists'}
                
        except Exception as e:
            return {'status': 'error', 'message': f'Error adding feed: {str(e)}'}
    
    def update_feed_entries(self, feed_id, url):
        try:
            feed_data = self.parse_rss_feed(url)
            if not feed_data['valid']:
                print(f"Error updating feed {feed_id}: {feed_data.get('error', 'Unknown error')}")
                return
                
            conn = sqlite3.connect('app.db')
            cursor = conn.cursor()
            
            for entry in feed_data['entries']:
                title = entry['title']
                link = entry['link']
                description = entry['description']
                published = entry['published']
                
                # Check if entry already exists
                cursor.execute('SELECT id FROM rss_entries WHERE feed_id = ? AND link = ?', (feed_id, link))
                if not cursor.fetchone():
                    cursor.execute('''
                        INSERT INTO rss_entries (feed_id, title, link, description, published)
                        VALUES (?, ?, ?, ?, ?)
                    ''', (feed_id, title, link, description, published))
            
            conn.commit()
            conn.close()
            
        except Exception as e:
            print(f"Error updating feed entries: {e}")
    
    def get_all_feeds(self):
        conn = sqlite3.connect('app.db')
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM rss_feeds ORDER BY created_at DESC')
        feeds = cursor.fetchall()
        conn.close()
        return feeds
    
    def get_feed_entries(self, feed_id=None, limit=50):
        conn = sqlite3.connect('app.db')
        cursor = conn.cursor()
        
        if feed_id:
            cursor.execute('''
                SELECT re.*, rf.name as feed_name 
                FROM rss_entries re 
                JOIN rss_feeds rf ON re.feed_id = rf.id 
                WHERE re.feed_id = ? 
                ORDER BY re.published DESC, re.created_at DESC 
                LIMIT ?
            ''', (feed_id, limit))
        else:
            cursor.execute('''
                SELECT re.*, rf.name as feed_name 
                FROM rss_entries re 
                JOIN rss_feeds rf ON re.feed_id = rf.id 
                ORDER BY re.published DESC, re.created_at DESC 
                LIMIT ?
            ''', (limit,))
        
        entries = cursor.fetchall()
        conn.close()
        return entries

# Initialize instances
scraper = WebScraper()
rss_manager = RSSManager()

# Routes
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/scraper')
def scraper_page():
    # Get recent scraped data
    conn = sqlite3.connect('app.db')
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM scraped_data ORDER BY scraped_at DESC LIMIT 10')
    recent_scrapes = cursor.fetchall()
    conn.close()
    
    return render_template('scraper.html', recent_scrapes=recent_scrapes)

@app.route('/scrape', methods=['POST'])
def scrape():
    url = request.form.get('url')
    if not url:
        return jsonify({'status': 'error', 'message': 'URL is required'})
    
    # Add protocol if missing
    if not url.startswith(('http://', 'https://')):
        url = 'https://' + url
    
    result = scraper.scrape_url(url)
    
    if result['status'] == 'success':
        scraper.save_scraped_data(result)
    
    return jsonify(result)

@app.route('/rss')
def rss_page():
    feeds = rss_manager.get_all_feeds()
    entries = rss_manager.get_feed_entries()
    return render_template('rss.html', feeds=feeds, entries=entries)

@app.route('/add_rss', methods=['POST'])
def add_rss():
    name = request.form.get('name')
    url = request.form.get('url')
    
    if not name or not url:
        return jsonify({'status': 'error', 'message': 'Name and URL are required'})
    
    result = rss_manager.add_feed(name, url)
    return jsonify(result)

@app.route('/update_feeds')
def update_feeds():
    feeds = rss_manager.get_all_feeds()
    for feed in feeds:
        rss_manager.update_feed_entries(feed[0], feed[2])  # feed_id, url
    
    return jsonify({'status': 'success', 'message': 'All feeds updated'})

@app.route('/feed/<int:feed_id>')
def view_feed(feed_id):
    entries = rss_manager.get_feed_entries(feed_id)
    conn = sqlite3.connect('app.db')
    cursor = conn.cursor()
    cursor.execute('SELECT name FROM rss_feeds WHERE id = ?', (feed_id,))
    feed_name = cursor.fetchone()
    conn.close()
    
    if not feed_name:
        flash('Feed not found', 'error')
        return redirect(url_for('rss_page'))
    
    return render_template('feed_entries.html', entries=entries, feed_name=feed_name[0])

if __name__ == '__main__':
    init_db()
    app.run(debug=True, host='0.0.0.0', port=5000)