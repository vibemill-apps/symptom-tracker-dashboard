import os
import sqlite3
from datetime import datetime
from flask import Flask, g, render_template, request, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'dev-secret-change-in-production')

# Database setup
DATABASE = os.path.join(app.instance_path, 'symptom_market.db')

def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(exception):
    db = g.pop('db', None)
    if db is not None:
        db.close()

def init_db():
    db = get_db()
    db.executescript('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            tokens INTEGER DEFAULT 10,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL
        );
        CREATE TABLE IF NOT EXISTS items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            price_tokens INTEGER DEFAULT 0,
            category_id INTEGER,
            user_id INTEGER NOT NULL,
            status TEXT DEFAULT 'available',
            image_filename TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (category_id) REFERENCES categories(id),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS interests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            message TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (item_id) REFERENCES items(id),
            FOREIGN KEY (user_id) REFERENCES users(id),
            UNIQUE(item_id, user_id)
        );
    ''')
    # Seed categories if empty
    cur = db.execute('SELECT COUNT(*) FROM categories')
    if cur.fetchone()[0] == 0:
        categories = ['Headache', 'Fatigue', 'Stomach Issues', 'Muscle Pain', 'Cold/Flu', 'Skin', 'Mental Health', 'Other']
        for cat in categories:
            db.execute('INSERT INTO categories (name) VALUES (?)', (cat,))
        # Seed demo users
        demo_pass = generate_password_hash('demo123')
        db.execute('INSERT OR IGNORE INTO users (username, password_hash, tokens) VALUES (?, ?, ?)',
                   ('demo_student', demo_pass, 20))
        db.execute('INSERT OR IGNORE INTO users (username, password_hash, tokens) VALUES (?, ?, ?)',
                   ('health_nerd', demo_pass, 15))
        # Seed demo listings
        db.execute('''INSERT INTO items (title, description, price_tokens, category_id, user_id, status)
            VALUES (?, ?, ?, (SELECT id FROM categories WHERE name=?), 
                    (SELECT id FROM users WHERE username=?), ?)''',
                   ('Chronic headaches – need advice', 'I have had tension headaches for 3 weeks. Anyone else? What helped?', 0, 'Headache', 'demo_student', 'available'))
        db.execute('''INSERT INTO items (title, description, price_tokens, category_id, user_id, status)
            VALUES (?, ?, ?, (SELECT id FROM categories WHERE name=?), 
                    (SELECT id FROM users WHERE username=?), ?)''',
                   ('Fatigue tracker spreadsheet', 'I built a Google Sheet to track sleep, caffeine, and energy levels. Sharing for 2 tokens.', 2, 'Fatigue', 'health_nerd', 'available'))
        db.execute('''INSERT INTO items (title, description, price_tokens, category_id, user_id, status)
            VALUES (?, ?, ?, (SELECT id FROM categories WHERE name=?), 
                    (SELECT id FROM users WHERE username=?), ?)''',
                   ('Stomach issues after dining hall food', 'Been getting bloated after lunch. Anyone else? Looking for tips.', 0, 'Stomach Issues', 'demo_student', 'available'))
        db.commit()

@app.before_request
def ensure_db():
    init_db()

# ---------- Auth ----------
@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form['username'].strip()
        password = request.form['password']
        if not username or not password:
            flash('Username and password required.')
            return render_template('register.html')
        db = get_db()
        try:
            db.execute('INSERT INTO users (username, password_hash) VALUES (?, ?)',
                       (username, generate_password_hash(password)))
            db.commit()
            flash('Registration successful! Please log in.')
            return redirect(url_for('login'))
        except sqlite3.IntegrityError:
            flash('Username already taken.')
    return render_template('register.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username'].strip()
        password = request.form['password']
        db = get_db()
        user = db.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        if user and check_password_hash(user['password_hash'], password):
            session['user_id'] = user['id']
            session['username'] = user['username']
            flash('Logged in successfully.')
            return redirect(url_for('index'))
        flash('Invalid username or password.')
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('Logged out.')
    return redirect(url_for('index'))

# ---------- Main routes ----------
@app.route('/')
def index():
    db = get_db()
    category_filter = request.args.get('category', '')
    search = request.args.get('search', '')
    query = '''SELECT items.*, users.username AS seller_name, categories.name AS category_name
               FROM items JOIN users ON items.user_id = users.id
               JOIN categories ON items.category_id = categories.id'''
    conditions = []
    params = []
    if category_filter:
        conditions.append('categories.name = ?')
        params.append(category_filter)
    if search:
        conditions.append('(items.title LIKE ? OR items.description LIKE ?)')
        params.extend(['%' + search + '%', '%' + search + '%'])
    if conditions:
        query += ' WHERE ' + ' AND '.join(conditions)
    query += ' ORDER BY items.created_at DESC'
    items = db.execute(query, params).fetchall()
    categories = db.execute('SELECT name FROM categories ORDER BY name').fetchall()
    return render_template('index.html', items=items, categories=categories,
                           selected_category=category_filter, search=search)

@app.route('/items/<int:item_id>')
def item_detail(item_id):
    db = get_db()
    item = db.execute('''SELECT items.*, users.username AS seller_name, categories.name AS category_name
                         FROM items JOIN users ON items.user_id = users.id
                         JOIN categories ON items.category_id = categories.id
                         WHERE items.id = ?''', (item_id,)).fetchone()
    if not item:
        flash('Item not found.')
        return redirect(url_for('index'))
    # Check if current user has expressed interest
    user_interested = False
    if 'user_id' in session:
        interest = db.execute('SELECT id FROM interests WHERE item_id = ? AND user_id = ?',
                              (item_id, session['user_id'])).fetchone()
        if interest:
            user_interested = True
    # Get all interests (for seller visibility)
    interests = db.execute('''SELECT interests.*, users.username
                              FROM interests JOIN users ON interests.user_id = users.id
                              WHERE interests.item_id = ? ORDER BY interests.created_at DESC''',
                           (item_id,)).fetchall()
    return render_template('item_detail.html', item=item, user_interested=user_interested,
                           interests=interests)

@app.route('/post', methods=['GET', 'POST'])
def post_item():
    if 'user_id' not in session:
        flash('Please log in to post a listing.')
        return redirect(url_for('login'))
    db = get_db()
    categories = db.execute('SELECT id, name FROM categories ORDER BY name').fetchall()
    if request.method == 'POST':
        title = request.form['title'].strip()
        description = request.form['description'].strip()
        price_tokens = request.form.get('price_tokens', 0, type=int)
        category_id = request.form.get('category_id', type=int)
        if not title or not description:
            flash('Title and description are required.')
            return render_template('post_item.html', categories=categories)
        # Handle image upload
        image_filename = None
        if 'image' in request.files:
            file = request.files['image']
            if file and file.filename:
                allowed = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
                ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
                if ext in allowed:
                    filename = secure_filename(file.filename)
                    # Ensure unique name
                    import uuid
                    unique_name = str(uuid.uuid4()) + '_' + filename
                    upload_dir = os.path.join(app.static_folder, 'uploads')
                    os.makedirs(upload_dir, exist_ok=True)
                    file.save(os.path.join(upload_dir, unique_name))
                    image_filename = unique_name
                else:
                    flash('Invalid image type. Allowed: png, jpg, jpeg, gif, webp')
        db.execute('''INSERT INTO items (title, description, price_tokens, category_id, user_id, image_filename)
                      VALUES (?, ?, ?, ?, ?, ?)''',
                   (title, description, price_tokens, category_id, session['user_id'], image_filename))
        db.commit()
        flash('Listing posted!')
        return redirect(url_for('index'))
    return render_template('post_item.html', categories=categories)

@app.route('/items/<int:item_id>/interest', methods=['POST'])
def express_interest(item_id):
    if 'user_id' not in session:
        flash('Please log in.')
        return redirect(url_for('login'))
    db = get_db()
    item = db.execute('SELECT * FROM items WHERE id = ?', (item_id,)).fetchone()
    if not item:
        flash('Item not found.')
        return redirect(url_for('index'))
    # Prevent owner from expressing interest in own item
    if item['user_id'] == session['user_id']:
        flash('You cannot express interest in your own listing.')
        return redirect(url_for('item_detail', item_id=item_id))
    try:
        message = request.form.get('message', '')
        db.execute('INSERT OR IGNORE INTO interests (item_id, user_id, message) VALUES (?, ?, ?)',
                   (item_id, session['user_id'], message))
        db.commit()
        flash('Interest recorded! The seller will see your message.')
    except Exception as e:
        flash('You already expressed interest.')
    return redirect(url_for('item_detail', item_id=item_id))

@app.route('/items/<int:item_id>/mark_sold', methods=['POST'])
def mark_sold(item_id):
    if 'user_id' not in session:
        flash('Please log in.')
        return redirect(url_for('login'))
    db = get_db()
    item = db.execute('SELECT * FROM items WHERE id = ?', (item_id,)).fetchone()
    if not item:
        flash('Item not found.')
        return redirect(url_for('index'))
    if item['user_id'] != session['user_id']:
        flash('Only the seller can mark as sold.')
        return redirect(url_for('item_detail', item_id=item_id))
    db.execute('UPDATE items SET status = ? WHERE id = ?', ('sold', item_id))
    db.commit()
    flash('Marked as sold!')
    return redirect(url_for('item_detail', item_id=item_id))

@app.route('/profile')
def profile():
    if 'user_id' not in session:
        flash('Please log in.')
        return redirect(url_for('login'))
    db = get_db()
    user = db.execute('SELECT * FROM users WHERE id = ?', (session['user_id'],)).fetchone()
    my_items = db.execute('''SELECT items.*, categories.name AS category_name
                             FROM items JOIN categories ON items.category_id = categories.id
                             WHERE items.user_id = ? ORDER BY items.created_at DESC''',
                          (session['user_id'],)).fetchall()
    my_interests = db.execute('''SELECT interests.*, items.title AS item_title, items.status AS item_status
                                 FROM interests JOIN items ON interests.item_id = items.id
                                 WHERE interests.user_id = ? ORDER BY interests.created_at DESC''',
                              (session['user_id'],)).fetchall()
    return render_template('profile.html', user=user, my_items=my_items, my_interests=my_interests)

if __name__ == '__main__':
    app.run(debug=True)
