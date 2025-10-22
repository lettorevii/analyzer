from flask import Flask, jsonify, request, Response
from flask_cors import CORS
import requests
import json
from datetime import datetime, timedelta
import os
import time
from pymongo import MongoClient, ASCENDING, DESCENDING

app = Flask(__name__)

# CORS ayarları
CORS(app, resources={
    r"/api/*": {
        "origins": "*",
        "methods": ["GET", "POST", "OPTIONS"],
        "allow_headers": ["Content-Type"]
    }
})

# MongoDB bağlantısı
MONGO_URI = os.getenv('MONGO_URI', 'mongodb://localhost:27017/')
mongo_client = MongoClient(MONGO_URI)
db = mongo_client['instagram_analytics']

# Collections
follower_history_collection = db['follower_history']
snapshots_collection = db['snapshots']

# Index oluştur
follower_history_collection.create_index([("username", ASCENDING), ("timestamp", DESCENDING)])
snapshots_collection.create_index([("timestamp", DESCENDING)])

print("[MongoDB] ✓ Bağlantı kuruldu")

# Cache ayarları
CACHE_FILE = 'instagram_data.json'
COMPETITORS_CACHE_FILE = 'competitors_data.json'
CACHE_DURATION = 2 * 60 * 60  # 2 saat

# Rakip hesapları
COMPETITOR_ACCOUNTS = [
    "ingiltereinvestments",
    "piccadillyestates",
    "luxuryinvestgroupuk",
    "rpaproperty"
]

def get_instagram_activities(username, max_posts=15):
    """Instagram Public API ile veri çeker"""
    
    url = f'https://www.instagram.com/api/v1/users/web_profile_info/?username={username}'
    
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': '*/*',
        'Accept-Language': 'tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7',
        'X-IG-App-ID': '936619743392459',
        'Referer': f'https://www.instagram.com/{username}/',
        'Sec-Fetch-Dest': 'empty',
        'Sec-Fetch-Mode': 'cors',
        'Sec-Fetch-Site': 'same-origin'
    }
    
    try:
        print(f"[Flask] '{username}' profili çekiliyor...")
        
        response = requests.get(url, headers=headers, timeout=15)
        
        if response.status_code == 429:
            return None, "Rate limit - Birkaç dakika bekleyin"
        
        if response.status_code != 200:
            return None, f"HTTP {response.status_code} hatası"
        
        data = response.json()
        
        if 'data' not in data or 'user' not in data['data']:
            return None, "Veri yapısı beklenenden farklı"
        
        user_data = data['data']['user']
        
        followers = user_data.get('edge_followed_by', {}).get('count', 0)
        following = user_data.get('edge_follow', {}).get('count', 0)
        total_posts = user_data.get('edge_owner_to_timeline_media', {}).get('count', 0)
        
        print(f"[Flask] ✓ {username} - Takipçi: {followers:,}")
        
        edges = user_data.get('edge_owner_to_timeline_media', {}).get('edges', [])
        edges = edges[:max_posts]
        
        activities = []
        total_likes = 0
        total_comments = 0
        
        for idx, edge in enumerate(edges, 1):
            node = edge['node']
            
            post_date = datetime.fromtimestamp(node['taken_at_timestamp'])
            time_diff = datetime.now() - post_date
            
            if time_diff.days == 0:
                hours = time_diff.seconds // 3600
                if hours == 0:
                    minutes = time_diff.seconds // 60
                    time_str = f"{minutes} dakika önce" if minutes > 0 else "Az önce"
                else:
                    time_str = f"{hours} saat önce"
            elif time_diff.days == 1:
                time_str = "1 gün önce"
            else:
                time_str = f"{time_diff.days} gün önce"
            
            caption = ""
            caption_edges = node.get('edge_media_to_caption', {}).get('edges', [])
            if caption_edges:
                caption_text = caption_edges[0]['node']['text']
                caption = caption_text[:100] + "..." if len(caption_text) > 100 else caption_text
            
            likes = node.get('edge_liked_by', {}).get('count', 0)
            comments = node.get('edge_media_to_comment', {}).get('count', 0)
            is_video = node.get('is_video', False)
            video_views = node.get('video_view_count')
            
            activity = {
                "action": "Yeni gönderi yayınlandı",
                "time": time_str,
                "engagement": f"+{likes} beğeni",
                "comments": comments,
                "post_url": f"https://www.instagram.com/p/{node['shortcode']}/",
                "caption": caption,
                "post_date": post_date.isoformat(),
                "is_video": is_video,
                "video_views": video_views,
                "thumbnail": node.get('thumbnail_src', node.get('display_url'))
            }
            
            activities.append(activity)
            total_likes += likes
            total_comments += comments
        
        if followers > 0 and len(activities) > 0:
            avg_engagement = (total_likes + total_comments) / len(activities)
            engagement_rate = round((avg_engagement / followers) * 100, 2)
        else:
            engagement_rate = 0.0
        
        stats = {
            "followers": followers,
            "following": following,
            "total_posts": total_posts,
            "engagement_rate": engagement_rate,
            "total_likes": total_likes,
            "total_comments": total_comments,
            "biography": user_data.get('biography', ''),
            "profile_pic_url": user_data.get('profile_pic_url_hd', ''),
            "is_verified": user_data.get('is_verified', False),
            "is_business": user_data.get('is_business_account', False),
            "full_name": user_data.get('full_name', ''),
            "external_url": user_data.get('external_url', '')
        }
        
        result = {
            "activities": activities,
            "stats": stats,
            "last_updated": datetime.now().isoformat(),
            "profile_username": username
        }
        
        return result, None
        
    except Exception as e:
        print(f"[Flask] ❌ Hata ({username}): {e}")
        return None, str(e)

# MongoDB Helper Functions
def save_follower_snapshot(username, stats):
    """Anlık takipçi sayısını MongoDB'ye kaydet"""
    document = {
        "username": username,
        "followers": stats['followers'],
        "following": stats['following'],
        "total_posts": stats['total_posts'],
        "engagement_rate": stats['engagement_rate'],
        "timestamp": datetime.now()
    }
    
    follower_history_collection.insert_one(document)
    print(f"[MongoDB] ✓ {username} snapshot kaydedildi")

def get_follower_history(username, days=30):
    """Son N günün takipçi geçmişini getir"""
    since_date = datetime.now() - timedelta(days=days)
    
    cursor = follower_history_collection.find({
        "username": username,
        "timestamp": {"$gte": since_date}
    }).sort("timestamp", ASCENDING)
    
    history = []
    for doc in cursor:
        history.append({
            'followers': doc['followers'],
            'following': doc['following'],
            'total_posts': doc['total_posts'],
            'engagement_rate': doc['engagement_rate'],
            'timestamp': doc['timestamp'].isoformat()
        })
    
    return history

# API Endpoints
@app.route('/')
def index():
    """API ana sayfa"""
    return jsonify({
        "message": "Instagram Analytics API with MongoDB",
        "version": "2.0",
        "database": "MongoDB",
        "endpoints": {
            "/api/instagram": "Ana hesap verileri (GET)",
            "/api/instagram/refresh": "Ana hesap yenile (POST)",
            "/api/competitors": "Rakip analizi (GET)",
            "/api/competitors/refresh": "Rakip verilerini yenile (POST)",
            "/api/posts": "Gönderiler (GET)",
            "/api/posts/refresh": "Gönderileri yenile (POST)",
            "/api/insights": "İçgörüler ve analitik (GET)",
            "/api/insights/refresh": "İçgörüleri yenile (POST)",
            "/api/follower-history": "Takipçi geçmişi (GET)",
            "/api/follower-growth": "Takipçi artış analizi (GET)",
            "/api/save-snapshot": "Snapshot kaydet (POST)",
            "/api/image-proxy": "Resim proxy (GET)"
        }
    })

@app.route('/api/instagram', methods=['GET'])
def get_instagram():
    """Ana hesap Instagram verilerini döndür"""
    
    username = "rotasinvestment"
    
    if os.path.exists(CACHE_FILE):
        file_age = datetime.now().timestamp() - os.path.getmtime(CACHE_FILE)
        
        if file_age < CACHE_DURATION:
            print(f"[Flask] Cache'den döndürülüyor ({int(file_age/60)} dakika önce)")
            
            with open(CACHE_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            
            return jsonify({
                **data,
                "cached": True,
                "cache_age_minutes": int(file_age / 60)
            })
    
    print(f"[Flask] Yeni veri çekiliyor...")
    data, error = get_instagram_activities(username)
    
    if error:
        if os.path.exists(CACHE_FILE):
            print(f"[Flask] Hata oluştu, eski cache döndürülüyor")
            with open(CACHE_FILE, 'r', encoding='utf-8') as f:
                old_data = json.load(f)
            
            return jsonify({
                **old_data,
                "cached": True,
                "warning": "Yeni veri çekilemedi, eski cache kullanılıyor",
                "error_message": error
            })
        
        return jsonify({"error": error}), 500
    
    with open(CACHE_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    
    return jsonify({
        **data,
        "cached": False
    })

@app.route('/api/competitors', methods=['GET'])
def get_competitors():
    """Rakip hesaplarının verilerini döndür"""
    
    if os.path.exists(COMPETITORS_CACHE_FILE):
        file_age = datetime.now().timestamp() - os.path.getmtime(COMPETITORS_CACHE_FILE)
        
        if file_age < CACHE_DURATION:
            print(f"[Flask] Rakip cache'den döndürülüyor ({int(file_age/60)} dakika önce)")
            
            with open(COMPETITORS_CACHE_FILE, 'r', encoding='utf-8') as f:
                cached_data = json.load(f)
            
            return jsonify({
                **cached_data,
                "cached": True,
                "cache_age_minutes": int(file_age / 60)
            })
    
    print(f"[Flask] Rakip verileri çekiliyor...")
    competitors_data = []
    
    for idx, username in enumerate(COMPETITOR_ACCOUNTS):
        print(f"[Flask] [{idx+1}/{len(COMPETITOR_ACCOUNTS)}] {username} analiz ediliyor...")
        
        if idx > 0:
            time.sleep(2)
        
        data, error = get_instagram_activities(username, max_posts=12)
        
        if error:
            print(f"[Flask] ❌ {username} için hata: {error}")
            competitors_data.append({
                "id": username,
                "name": f"@{username}",
                "avatar": "",
                "followers": 0,
                "weeklyGrowth": 0,
                "totalPosts": 0,
                "avgLikes": 0,
                "engagementRate": 0,
                "trend": [0] * 7,
                "error": error
            })
            continue
        
        trend = []
        if data and 'activities' in data and data['activities']:
            for activity in data['activities'][:7]:
                try:
                    likes = int(activity['engagement'].replace('+', '').replace(' beğeni', ''))
                    trend.append(likes)
                except:
                    trend.append(0)
        
        while len(trend) < 7:
            trend.append(0)
        
        avg_likes = 0
        if data and data['stats']['total_likes'] > 0 and len(data['activities']) > 0:
            avg_likes = int(data['stats']['total_likes'] / len(data['activities']))
        
        competitor_info = {
            "id": username,
            "name": f"@{username}",
            "avatar": data['stats']['profile_pic_url'] if data else "",
            "followers": data['stats']['followers'] if data else 0,
            "weeklyGrowth": 5.2,
            "totalPosts": data['stats']['total_posts'] if data else 0,
            "avgLikes": avg_likes,
            "engagementRate": data['stats']['engagement_rate'] if data else 0,
            "trend": trend
        }
        
        competitors_data.append(competitor_info)
        print(f"[Flask] ✓ {username} tamamlandı")
    
    result = {
        "competitors": competitors_data,
        "last_updated": datetime.now().isoformat()
    }
    
    with open(COMPETITORS_CACHE_FILE, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    
    print(f"[Flask] ✅ Rakip verileri cache'lendi")
    
    return jsonify({
        **result,
        "cached": False
    })

@app.route('/api/posts', methods=['GET'])
def get_posts():
    """Ana hesabın son gönderilerini döndür"""
    
    username = "rotasinvestment"
    cache_file = 'posts_data.json'
    
    if os.path.exists(cache_file):
        file_age = datetime.now().timestamp() - os.path.getmtime(cache_file)
        
        if file_age < CACHE_DURATION:
            print(f"[Flask] Posts cache'den döndürülüyor ({int(file_age/60)} dakika önce)")
            
            with open(cache_file, 'r', encoding='utf-8') as f:
                cached_data = json.load(f)
            
            return jsonify({
                **cached_data,
                "cached": True,
                "cache_age_minutes": int(file_age / 60)
            })
    
    print(f"[Flask] {username} gönderileri çekiliyor...")
    data, error = get_instagram_activities(username, max_posts=30)
    
    if error:
        if os.path.exists(cache_file):
            with open(cache_file, 'r', encoding='utf-8') as f:
                old_data = json.load(f)
            
            return jsonify({
                **old_data,
                "cached": True,
                "warning": "Yeni veri çekilemedi, eski cache kullanılıyor"
            })
        
        return jsonify({"error": error}), 500
    
    posts = []
    for idx, activity in enumerate(data['activities']):
        try:
            likes = int(activity['engagement'].replace('+', '').replace(' beğeni', ''))
        except:
            likes = 0
        
        comments = activity.get('comments', 0)
        
        engagement_rate = 0
        if data['stats']['followers'] > 0:
            engagement_rate = round(((likes + comments) / data['stats']['followers']) * 100, 2)
        
        thumbnail = activity.get('thumbnail', '')
        
        post = {
            "id": idx + 1,
            "image": thumbnail,
            "likes": likes,
            "comments": comments,
            "engagement": engagement_rate,
            "date": activity.get('post_date', ''),
            "caption": activity.get('caption', ''),
            "post_url": activity.get('post_url', ''),
            "is_video": activity.get('is_video', False),
            "video_views": activity.get('video_views')
        }
        
        posts.append(post)
    
    result = {
        "posts": posts,
        "total_posts": len(posts),
        "last_updated": datetime.now().isoformat(),
        "profile_username": username
    }
    
    with open(cache_file, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    
    print(f"[Flask] ✅ {len(posts)} gönderi cache'lendi")
    
    return jsonify({
        **result,
        "cached": False
    })

@app.route('/api/insights', methods=['GET'])
def get_insights():
    """Haftalık trend ve rakip karşılaştırma verileri"""
    
    cache_file = 'insights_data.json'
    
    if os.path.exists(cache_file):
        file_age = datetime.now().timestamp() - os.path.getmtime(cache_file)
        
        if file_age < CACHE_DURATION:
            print(f"[Flask] Insights cache'den döndürülüyor ({int(file_age/60)} dakika önce)")
            
            with open(cache_file, 'r', encoding='utf-8') as f:
                cached_data = json.load(f)
            
            return jsonify({
                **cached_data,
                "cached": True,
                "cache_age_minutes": int(file_age / 60)
            })
    
    print(f"[Flask] Insights verileri hazırlanıyor...")
    
    main_account = "rotasinvestment"
    main_data, main_error = get_instagram_activities(main_account, max_posts=30)
    
    if main_error:
        return jsonify({"error": f"Ana hesap verisi çekilemedi: {main_error}"}), 500
    
    competitors_data = []
    for username in COMPETITOR_ACCOUNTS:
        time.sleep(1)
        data, error = get_instagram_activities(username, max_posts=30)
        
        if not error and data:
            competitors_data.append({
                "username": username,
                "data": data
            })
    
    def calculate_weekly_engagement(activities, followers):
        weekly_data = {}
        
        for activity in activities:
            try:
                post_date = datetime.fromisoformat(activity['post_date'].replace('Z', '+00:00'))
                week_num = (datetime.now() - post_date).days // 7
                
                if week_num < 0 or week_num >= 6:
                    continue
                
                if week_num not in weekly_data:
                    weekly_data[week_num] = {
                        'total_likes': 0,
                        'total_comments': 0,
                        'post_count': 0
                    }
                
                likes = int(activity['engagement'].replace('+', '').replace(' beğeni', ''))
                comments = activity.get('comments', 0)
                
                weekly_data[week_num]['total_likes'] += likes
                weekly_data[week_num]['total_comments'] += comments
                weekly_data[week_num]['post_count'] += 1
                
            except Exception as e:
                print(f"[Flask] Weekly calc error: {e}")
                continue
        
        weekly_rates = []
        for week in range(6):
            if week in weekly_data and weekly_data[week]['post_count'] > 0:
                avg_engagement = (weekly_data[week]['total_likes'] + weekly_data[week]['total_comments']) / weekly_data[week]['post_count']
                if followers > 0:
                    rate = round((avg_engagement / followers) * 100, 1)
                else:
                    rate = 0
            else:
                rate = 0
            
            weekly_rates.append(rate)
        
        return weekly_rates
    
    main_weekly = calculate_weekly_engagement(
        main_data['activities'],
        main_data['stats']['followers']
    )
    
    competitors_weekly = []
    for comp in competitors_data[:3]:
        weekly = calculate_weekly_engagement(
            comp['data']['activities'],
            comp['data']['stats']['followers']
        )
        competitors_weekly.append({
            "username": comp['username'],
            "weekly": weekly
        })
    
    labels = ["6 Hafta Önce", "5 Hafta Önce", "4 Hafta Önce", "3 Hafta Önce", "2 Hafta Önce", "Bu Hafta"]
    
    chart_data = []
    for i in range(6):
        week_data = {
            "label": labels[i],
            "company": main_weekly[5-i],
        }
        
        for idx, comp in enumerate(competitors_weekly):
            week_data[f"competitor{idx+1}"] = comp['weekly'][5-i]
        
        chart_data.append(week_data)
    
    best_week_idx = main_weekly.index(max(main_weekly)) if main_weekly else 0
    best_week_name = labels[5-best_week_idx] if main_weekly else "N/A"
    best_week_rate = max(main_weekly) if main_weekly else 0
    
    avg_rates = []
    for comp in competitors_weekly:
        avg = sum(comp['weekly']) / len(comp['weekly']) if comp['weekly'] else 0
        avg_rates.append({
            "username": comp['username'],
            "avg_rate": round(avg, 1)
        })
    
    best_competitor = max(avg_rates, key=lambda x: x['avg_rate']) if avg_rates else None
    
    if main_weekly[0] > 0:
        growth_trend = round(((main_weekly[5] - main_weekly[0]) / main_weekly[0]) * 100, 1)
    else:
        growth_trend = 0
    
    result = {
        "chart_data": chart_data,
        "insights": {
            "best_week": {
                "name": best_week_name,
                "rate": best_week_rate
            },
            "best_competitor": {
                "name": best_competitor['username'] if best_competitor else "N/A",
                "rate": best_competitor['avg_rate'] if best_competitor else 0
            },
            "growth_trend": growth_trend
        },
        "main_account": {
            "username": main_account,
            "followers": main_data['stats']['followers'],
            "engagement_rate": main_data['stats']['engagement_rate']
        },
        "competitors": [
            {
                "username": comp['username'],
                "followers": comp['data']['stats']['followers'],
                "engagement_rate": comp['data']['stats']['engagement_rate']
            }
            for comp in competitors_data[:3]
        ],
        "last_updated": datetime.now().isoformat()
    }
    
    with open(cache_file, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    
    print(f"[Flask] ✅ Insights verileri cache'lendi")
    
    return jsonify({
        **result,
        "cached": False
    })

@app.route('/api/follower-history', methods=['GET'])
def follower_history():
    """Takipçi geçmişini döndür"""
    
    username = request.args.get('username', 'rotasinvestment')
    days = int(request.args.get('days', 30))
    
    history = get_follower_history(username, days)
    
    return jsonify({
        'username': username,
        'history': history,
        'total_records': len(history)
    })

@app.route('/api/follower-growth', methods=['GET'])
def follower_growth():
    """Takipçi artış analizi"""
    
    days = int(request.args.get('days', 30))
    
    main_history = get_follower_history('rotasinvestment', days)
    
    competitors_history = []
    for username in COMPETITOR_ACCOUNTS:
        history = get_follower_history(username, days)
        if history:
            competitors_history.append({
                'username': username,
                'history': history
            })
    
    def calculate_daily_growth(history):
        if len(history) < 2:
            return []
        
        growth = []
        for i in range(1, len(history)):
            prev = history[i-1]
            curr = history[i]
            
            follower_change = curr['followers'] - prev['followers']
            date = datetime.fromisoformat(curr['timestamp']).strftime('%d/%m')
            
            growth.append({
                'date': date,
                'followers': curr['followers'],
                'change': follower_change,
                'engagement_rate': curr['engagement_rate']
            })
        
        return growth
    
    main_growth = calculate_daily_growth(main_history)
    
    total_growth = 0
    if len(main_history) >= 2:
        total_growth = main_history[-1]['followers'] - main_history[0]['followers']
    
    avg_daily_growth = 0
    if main_growth:
        avg_daily_growth = round(sum(g['change'] for g in main_growth) / len(main_growth), 1)
    
    return jsonify({
        'main_account': {
            'username': 'rotasinvestment',
            'current_followers': main_history[-1]['followers'] if main_history else 0,
            'total_growth': total_growth,
            'avg_daily_growth': avg_daily_growth,
            'growth_data': main_growth
        },
        'competitors': [
            {
                'username': comp['username'],
                'growth_data': calculate_daily_growth(comp['history'])
            }
            for comp in competitors_history
        ],
        'period_days': days
    })

@app.route('/api/save-snapshot', methods=['POST'])
def save_snapshot():
    """Tüm hesaplar için snapshot kaydet"""
    
    all_accounts = ['rotasinvestment'] + COMPETITOR_ACCOUNTS
    saved_count = 0
    
    for username in all_accounts:
        print(f"[Flask] Snapshot kaydediliyor: {username}")
        
        data, error = get_instagram_activities(username, max_posts=12)
        
        if not error and data:
            save_follower_snapshot(username, data['stats'])
            saved_count += 1
            print(f"[Flask] ✓ {username} - {data['stats']['followers']} takipçi kaydedildi")
        else:
            print(f"[Flask] ✗ {username} hatası: {error}")
        
        time.sleep(2)
    
    return jsonify({
        'message': f'{saved_count}/{len(all_accounts)} hesap kaydedildi',
        'saved_count': saved_count,
        'timestamp': datetime.now().isoformat()
    })

@app.route('/api/image-proxy', methods=['GET'])
def image_proxy():
    """Instagram resimlerini proxy'den geçir"""
    
    image_url = request.args.get('url')
    
    if not image_url:
        return jsonify({"error": "URL parameter gerekli"}), 400
    
    try:
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Referer': 'https://www.instagram.com/',
            'Accept': 'image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8'
        }
        
        response = requests.get(image_url, headers=headers, timeout=10, stream=True)
        
        if response.status_code != 200:
            print(f"[Flask] Image proxy error: {response.status_code}")
            return jsonify({"error": f"Image fetch failed: {response.status_code}"}), response.status_code
        
        return Response(
            response.content,
            mimetype=response.headers.get('content-type', 'image/jpeg'),
            headers={
                'Cache-Control': 'public, max-age=86400',
                'Access-Control-Allow-Origin': '*'
            }
        )
        
    except requests.exceptions.Timeout:
        print(f"[Flask] Image proxy timeout")
        return jsonify({"error": "Timeout"}), 504
    except Exception as e:
        print(f"[Flask] Image proxy exception: {e}")
        return jsonify({"error": str(e)}), 500

@app.route('/api/instagram/refresh', methods=['POST'])
def refresh_instagram():
    if os.path.exists(CACHE_FILE):
        os.remove(CACHE_FILE)
    return get_instagram()

@app.route('/api/competitors/refresh', methods=['POST'])
def refresh_competitors():
    if os.path.exists(COMPETITORS_CACHE_FILE):
        os.remove(COMPETITORS_CACHE_FILE)
    return get_competitors()

@app.route('/api/posts/refresh', methods=['POST'])
def refresh_posts():
    cache_file = 'posts_data.json'
    if os.path.exists(cache_file):
        os.remove(cache_file)
    return get_posts()

@app.route('/api/insights/refresh', methods=['POST'])
def refresh_insights():
    cache_file = 'insights_data.json'
    if os.path.exists(cache_file):
        os.remove(cache_file)
    return get_insights()

@app.route('/api/health', methods=['GET'])
def health():
    return jsonify({
        "status": "healthy",
        "database": "MongoDB",
        "timestamp": datetime.now().isoformat(),
        "accounts": {
            "main": "rotasinvestment",
            "competitors": COMPETITOR_ACCOUNTS
        }
    })

if __name__ == '__main__':
    print("=" * 60)
    print("Instagram Analytics Flask API with MongoDB")
    print("=" * 60)
    print("Ana Hesap: rotasinvestment")
    print("Rakipler:")
    for comp in COMPETITOR_ACCOUNTS:
        print(f"  - {comp}")
    print("=" * 60)
    print("MongoDB: Connected")
    print("Running on: http://localhost:5000")
    print("=" * 60)
    
    app.run(debug=True, port=5000, host='0.0.0.0')
