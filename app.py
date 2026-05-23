import os
import sqlite3
import datetime
import functools
import uuid
from flask import Flask, g, render_template, request, redirect, url_for, session, flash, jsonify
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from authlib.integrations.flask_client import OAuth
from dotenv import load_dotenv
from datetime import timedelta

app = Flask(__name__, template_folder='templates')

# --- CONFIGURATION ---
load_dotenv()
app.secret_key = os.environ.get('FLASK_SECRET_KEY', 'malipress-secret-2024')
app.config['UPLOAD_FOLDER'] = os.environ.get('UPLOAD_FOLDER', 'static/uploads')
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=7)
app.config['ORANGE_CLIENT_ID'] = os.environ.get('ORANGE_CLIENT_ID')
app.config['ORANGE_SECRET_KEY'] = os.environ.get('ORANGE_SECRET_KEY')

# --- CONFIGURATION GOOGLE ---
GOOGLE_CLIENT_ID = os.environ.get('GOOGLE_CLIENT_ID', '')
GOOGLE_CLIENT_SECRET = os.environ.get('GOOGLE_CLIENT_SECRET', '')

oauth = OAuth(app)

if GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET:
    google = oauth.register(
        name='google',
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
        server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',
        client_kwargs={'scope': 'openid email profile'}
    )
else:
    google = None

# --- BASE DE DONNÉES ---
class DictRow(dict):
    """
    Ligne SQL universelle : supporte row['col'], row[0], row.get('col'), .keys()
    Compatible avec sqlite3.Row ET les templates Jinja2 (.get, in, items…)
    """
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)

def dict_factory(cursor, row):
    d = DictRow()
    for idx, col in enumerate(cursor.description):
        d[col[0]] = row[idx]
    return d

def get_db_connection():
    db = getattr(g, '_database', None)
    if db is None:
        db = g._database = sqlite3.connect('malipress.db')
        db.row_factory = dict_factory
    return db

@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()

# --- INITIALISATION DB ---
def init_db():
    db = sqlite3.connect('malipress.db')
    cursor = db.cursor()
    try:
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS prestataires (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nom TEXT NOT NULL,
                email TEXT,
                telephone TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL,
                role TEXT NOT NULL,
                metier TEXT,
                ville TEXT DEFAULT 'Bamako',
                statut TEXT DEFAULT 'Gratuit',
                photo_profil TEXT DEFAULT 'default_user.png',
                date_expiration_premium DATETIME,
                date_inscription TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS produits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vendeur_id INTEGER,
                nom_produit TEXT,
                prix INTEGER,
                categorie TEXT,
                image TEXT,
                description TEXT,
                vues INTEGER DEFAULT 0,
                date_creation TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(vendeur_id) REFERENCES prestataires(id) ON DELETE CASCADE
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                expediteur_id INTEGER NOT NULL,
                destinataire_id INTEGER NOT NULL,
                contenu TEXT NOT NULL,
                lu INTEGER DEFAULT 0,
                date_envoi TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(expediteur_id) REFERENCES prestataires(id),
                FOREIGN KEY(destinataire_id) REFERENCES prestataires(id)
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS evaluations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cible_id INTEGER,
                auteur_id INTEGER,
                note INTEGER CHECK(note >= 1 AND note <= 5),
                commentaire TEXT,
                date_publi TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(cible_id) REFERENCES prestataires(id)
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS favoris (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                produit_id INTEGER,
                FOREIGN KEY(user_id) REFERENCES prestataires(id),
                FOREIGN KEY(produit_id) REFERENCES produits(id) ON DELETE CASCADE
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS preuves_de_paiement (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vendeur_id INTEGER NOT NULL,
                image_path TEXT NOT NULL,
                statut_paiement TEXT DEFAULT 'En attente de paiement',
                date_envoi TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (vendeur_id) REFERENCES prestataires (id) ON DELETE CASCADE
            )
        ''')
        db.commit()
        print("✅ Base de données prête.")
    except sqlite3.OperationalError as e:
        print(f"❌ Erreur SQL : {e}")
    finally:
        db.close()

# --- UTILITAIRES ---
def verifier_expiration_premium():
    """Vérifie et rétrograde les comptes Premium expirés."""
    db = sqlite3.connect('malipress.db')
    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    try:
        db.execute('''
            UPDATE prestataires 
            SET statut = 'Gratuit', date_expiration_premium = NULL
            WHERE statut = 'Premium' AND date_expiration_premium IS NOT NULL AND date_expiration_premium < ?
        ''', (now,))
        db.commit()
    finally:
        db.close()

# --- DECORATEURS ---
def login_required(view):
    @functools.wraps(view)
    def wrapped_view(**kwargs):
        if 'id' not in session:
            flash("Veuillez vous connecter.")
            return redirect(url_for('login'))
        return view(**kwargs)
    return wrapped_view

def admin_required(view):
    @functools.wraps(view)
    def wrapped_view(**kwargs):
        if 'id' not in session or session.get('role') != 'Admin':
            flash("Accès réservé aux administrateurs.")
            return redirect(url_for('login'))
        return view(**kwargs)
    return wrapped_view

# ============================================================
# ROUTES PUBLIQUES
# ============================================================

@app.route('/')
def bienvenue():
    return render_template('bienvenue.html')

@app.route('/home')
def index():
    verifier_expiration_premium()
    db = get_db_connection()
    produits = []
    try:
        query = '''
            SELECT p.*, pr.role as role_vendeur, pr.statut, pr.nom as nom_vendeur, 
                   pr.ville, pr.photo_profil as vendeur_photo
            FROM produits p 
            LEFT JOIN prestataires pr ON p.vendeur_id = pr.id 
            ORDER BY CASE WHEN pr.statut = 'Premium' THEN 0 ELSE 1 END, p.id DESC
        '''
        produits = db.execute(query).fetchall()
    except Exception as e:
        print(f"Erreur SQL /home : {e}")
        produits = []

    products_list = []
    for p in produits:
        row = dict(p)
        row['is_premium'] = (row.get('statut') == 'Premium')
        products_list.append(row)

    return render_template('index.html', produits=products_list)

@app.route('/recherche')
def recherche():
    q = request.args.get('q', '').strip()
    categorie = request.args.get('categorie', '').strip()
    ville = request.args.get('ville', '').strip()
    db = get_db_connection()

    conditions = []
    params = []
    order_logic = "ORDER BY CASE WHEN pr.statut = 'Premium' THEN 0 ELSE 1 END ASC, p.id DESC"

    if q:
        conditions.append("(p.nom_produit LIKE ? OR p.description LIKE ? OR pr.ville LIKE ?)")
        search_term = f"%{q}%"
        params.extend([search_term, search_term, search_term])
    if categorie:
        conditions.append("p.categorie = ?")
        params.append(categorie)
    if ville:
        conditions.append("pr.ville LIKE ?")
        params.append(f"%{ville}%")

    where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    query = f'''
        SELECT p.*, pr.role as role_vendeur, pr.statut, pr.nom as nom_vendeur, 
               pr.ville, pr.photo_profil as vendeur_photo
        FROM produits p
        JOIN prestataires pr ON p.vendeur_id = pr.id
        {where_clause}
        {order_logic}
    '''
    rows = db.execute(query, params).fetchall()
    db.close()
    produits = []
    for p in rows:
        p['is_premium'] = (p.get('statut') == 'Premium')
        produits.append(p)
    return render_template('index.html', produits=produits, search_query=q)

@app.route('/profil/<int:vendeur_id>')
def profil_vendeur(vendeur_id):
    db = get_db_connection()
    vendeur = db.execute('SELECT * FROM prestataires WHERE id = ?', (vendeur_id,)).fetchone()
    if not vendeur:
        flash("Vendeur introuvable.")
        return redirect(url_for('index'))
    produits = db.execute(
        'SELECT * FROM produits WHERE vendeur_id = ? ORDER BY id DESC', (vendeur_id,)
    ).fetchall()
    avis = db.execute('''
        SELECT e.*, p.nom as auteur_nom, p.photo_profil as auteur_photo
        FROM evaluations e
        JOIN prestataires p ON e.auteur_id = p.id
        WHERE e.cible_id = ?
        ORDER BY e.date_publi DESC
    ''', (vendeur_id,)).fetchall()
    note_moy = db.execute(
        'SELECT AVG(note) as moy FROM evaluations WHERE cible_id = ?', (vendeur_id,)
    ).fetchone()['moy']
    db.close()
    return render_template('profil.html', vendeur=vendeur, produits=produits,
                           avis=avis, note_moyenne=round(note_moy, 1) if note_moy else None)

@app.route('/produit/<int:id>')
def details_produit(id):
    db = get_db_connection()
    db.execute('UPDATE produits SET vues = vues + 1 WHERE id = ?', (id,))
    db.commit()
    produit = db.execute('SELECT * FROM produits WHERE id = ?', (id,)).fetchone()
    if not produit:
        flash("Produit introuvable.")
        return redirect(url_for('index'))
    vendeur = db.execute('SELECT * FROM prestataires WHERE id = ?', (produit['vendeur_id'],)).fetchone()
    avis = db.execute('''
        SELECT e.*, p.nom as auteur_nom
        FROM evaluations e
        JOIN prestataires p ON e.auteur_id = p.id
        WHERE e.cible_id = ?
        ORDER BY e.date_publi DESC
    ''', (produit['vendeur_id'],)).fetchall()
    db.close()
    return render_template('details.html', produit=produit, vendeur=vendeur, avis=avis)

# ============================================================
# AUTHENTIFICATION
# ============================================================

@app.route('/inscription', methods=['GET', 'POST'])
def inscription():
    if request.method == 'POST':
        nom = request.form['nom']
        tel = request.form['telephone']
        pw = generate_password_hash(request.form['password'])
        role = request.form['role']
        ville = request.form.get('ville', 'Bamako')
        metier = request.form.get('metier', '')
        email = request.form.get('email', '')
        file = request.files.get('photo_profil')
        filename = "default_user.png"

        if file and file.filename != '':
            ext = file.filename.rsplit('.', 1)[-1].lower()
            filename = secure_filename(f"profil_{tel}.{ext}")
            file.save(os.path.join('static/uploads', filename))

        db = get_db_connection()
        try:
            cursor = db.execute('''
                INSERT INTO prestataires (nom, email, telephone, password, role, ville, metier, statut, photo_profil) 
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (nom, email, tel, pw, role, ville, metier, 'Gratuit', filename))
            db.commit()
            flash("Compte créé avec succès ! Connectez-vous.")
            return redirect(url_for('login'))
        except sqlite3.IntegrityError:
            flash("Ce numéro de téléphone est déjà utilisé !")
        finally:
            db.close()

    return render_template('inscription.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if 'id' in session:
        return redirect(url_for('mon_espace'))
    if request.method == 'POST':
        telephone = request.form.get('telephone', '').strip()
        password = request.form.get('password', '')
        db = get_db_connection()
        user = db.execute('SELECT * FROM prestataires WHERE telephone = ?', (telephone,)).fetchone()
        db.close()

        if user and check_password_hash(user['password'], password):
            session.permanent = True
            session['id'] = user['id']
            session['nom'] = user['nom']
            session['role'] = user['role']
            session['photo'] = user['photo_profil']
            return redirect(url_for('mon_espace'))
        else:
            flash("Numéro ou mot de passe incorrect.")

    return render_template('login.html')

@app.route('/login/google')
def login_google():
    if not google:
        flash("Connexion Google non configurée.")
        return redirect(url_for('login'))
    redirect_uri = url_for('authorize_google', _external=True)
    return google.authorize_redirect(redirect_uri)

@app.route('/authorize/google')
def authorize_google():
    if not google:
        return redirect(url_for('login'))
    try:
        token = google.authorize_access_token()
        user_info = google.parse_id_token(token)
        email = user_info.get('email')
        nom = user_info.get('name')

        conn = get_db_connection()
        user = conn.execute('SELECT * FROM prestataires WHERE email = ?', (email,)).fetchone()

        if user:
            session['id'] = user['id']
            session['nom'] = user['nom']
            session['role'] = user['role']
            session['photo'] = user['photo_profil']
            flash(f"Bon retour, {user['nom']} !")
        else:
            # Téléphone fictif pour Google (email utilisé comme identifiant unique)
            cursor = conn.execute('''
                INSERT INTO prestataires (nom, email, telephone, password, role, ville, photo_profil, statut) 
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (nom, email, email, 'google_auth', 'Client', 'Bamako',
                  user_info.get('picture', 'default_user.png'), 'Gratuit'))
            conn.commit()
            session['id'] = cursor.lastrowid
            session['nom'] = nom
            session['role'] = 'Client'
            flash("Compte créé avec Google ! Complétez votre profil.")

        conn.close()
        return redirect(url_for('mon_espace'))
    except Exception as e:
        print(f"Erreur Google Login : {e}")
        flash("Erreur lors de la connexion avec Google.")
        return redirect(url_for('login'))

@app.route('/logout')
def logout():
    session.clear()
    flash("Vous avez été déconnecté.")
    return redirect(url_for('bienvenue'))

# ============================================================
# ESPACE UTILISATEUR
# ============================================================

@app.route('/mon-espace')
@login_required
def mon_espace():
    verifier_expiration_premium()
    db = get_db_connection()
    user_id = session['id']
    user = db.execute('SELECT * FROM prestataires WHERE id = ?', (user_id,)).fetchone()

    if not user:
        session.clear()
        flash("Session expirée, merci de vous reconnecter.")
        return redirect(url_for('login'))

    # Mise à jour session si statut a changé
    session['role'] = user['role']

    my_products = []
    if user['role'] != 'Client':
        my_products = db.execute(
            'SELECT * FROM produits WHERE vendeur_id = ? ORDER BY id DESC', (user_id,)
        ).fetchall()

    unread = db.execute(
        'SELECT COUNT(*) as c FROM messages WHERE destinataire_id = ? AND lu = 0', (user_id,)
    ).fetchone()['c']

    db.close()
    return render_template('dashboard.html', user=user, items=my_products, unread_count=unread)

@app.route('/modifier-profil', methods=['GET', 'POST'])
@login_required
def modifier_profil():
    db = get_db_connection()
    if request.method == 'POST':
        nom = request.form.get('nom', '').strip()
        metier = request.form.get('metier', '').strip()
        ville = request.form.get('ville', '').strip()
        email = request.form.get('email', '').strip()
        file = request.files.get('photo')

        if file and file.filename != '':
            filename = secure_filename(f"user_{session['id']}_{file.filename}")
            file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
            db.execute('UPDATE prestataires SET photo_profil = ? WHERE id = ?', (filename, session['id']))
            session['photo'] = filename

        db.execute(
            'UPDATE prestataires SET nom = ?, metier = ?, ville = ?, email = ? WHERE id = ?',
            (nom, metier, ville, email, session['id'])
        )
        db.commit()
        session['nom'] = nom
        flash("Profil mis à jour avec succès.")
        return redirect(url_for('mon_espace'))

    user = db.execute('SELECT * FROM prestataires WHERE id = ?', (session['id'],)).fetchone()
    db.close()
    return render_template('modifier-profil.html', user=user)

# ============================================================
# PRODUITS
# ============================================================

@app.route('/ajouter-produit', methods=['GET', 'POST'])
@login_required
def ajouter_produit():
    db = get_db_connection()
    user = db.execute('SELECT role, statut FROM prestataires WHERE id = ?', (session['id'],)).fetchone()

    if user['role'] == 'Client':
        db.close()
        flash("Seuls les vendeurs peuvent publier des produits.")
        return redirect(url_for('index'))

    if request.method == 'POST':
        # Limite 5 produits/mois pour les comptes Gratuits
        if user['statut'] != 'Premium':
            debut_mois = datetime.datetime.now().replace(
                day=1, hour=0, minute=0, second=0, microsecond=0
            ).strftime('%Y-%m-%d %H:%M:%S')
            count = db.execute(
                'SELECT COUNT(id) as cnt FROM produits WHERE vendeur_id = ? AND date_creation >= ?',
                (session['id'], debut_mois)
            )['cnt']
            if count >= 5:
                db.close()
                flash("Limite atteinte ! Les comptes Gratuits sont limités à 5 publications par mois. Passez Premium !")
                return redirect(url_for('paiement'))

        file = request.files.get('image')
        filename = "default.png"
        if file and file.filename != '':
            filename = secure_filename(
                f"{session['id']}_{int(datetime.datetime.now().timestamp())}_{file.filename}"
            )
            file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))

        db.execute('''
            INSERT INTO produits (vendeur_id, nom_produit, prix, image, description, categorie, vues, date_creation) 
            VALUES (?, ?, ?, ?, ?, ?, 0, ?)
        ''', (
            session['id'],
            request.form['nom_produit'],
            request.form['prix'],
            f"uploads/{filename}",
            request.form['description'],
            request.form.get('categorie', 'Général'),
            datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        ))
        db.commit()
        db.close()
        flash("Produit publié avec succès !")
        return redirect(url_for('mon_espace'))

    db.close()
    return render_template('ajouter-produit.html', role=user['role'], statut=user['statut'])

@app.route('/modifier/<int:id>', methods=['GET', 'POST'])
@login_required
def modifier_produit(id):
    db = get_db_connection()
    produit = db.execute(
        'SELECT * FROM produits WHERE id = ? AND vendeur_id = ?', (id, session['id'])
    ).fetchone()

    if not produit:
        flash("Accès non autorisé ou produit introuvable.")
        db.close()
        return redirect(url_for('mon_espace'))

    if request.method == 'POST':
        file = request.files.get('image')
        filename = produit['image']
        if file and file.filename != '':
            new_filename = secure_filename(f"{session['id']}_{file.filename}")
            file.save(os.path.join(app.config['UPLOAD_FOLDER'], new_filename))
            filename = f"uploads/{new_filename}"

        db.execute(
            'UPDATE produits SET nom_produit=?, prix=?, description=?, categorie=?, image=? WHERE id=?',
            (request.form['nom_produit'], request.form['prix'],
             request.form['description'], request.form.get('categorie', 'Général'), filename, id)
        )
        db.commit()
        db.close()
        flash("Produit modifié avec succès.")
        return redirect(url_for('mon_espace'))

    db.close()
    return render_template('modifier-produit.html', produit=produit)

@app.route('/supprimer-produit/<int:id>')
@login_required
def supprimer_produit(id):
    db = get_db_connection()
    produit = db.execute('SELECT * FROM produits WHERE id = ?', (id,)).fetchone()
    if produit and (produit['vendeur_id'] == session['id'] or session.get('role') == 'Admin'):
        db.execute('DELETE FROM produits WHERE id = ?', (id,))
        db.commit()
        flash("Produit supprimé.")
    else:
        flash("Action non autorisée.")
    db.close()
    return redirect(url_for('mon_espace'))

# ============================================================
# FAVORIS
# ============================================================

@app.route('/favoris')
@login_required
def mes_favoris():
    db = get_db_connection()
    favoris = db.execute('''
        SELECT p.* FROM produits p 
        JOIN favoris f ON p.id = f.produit_id 
        WHERE f.user_id = ?
    ''', (session['id'],)).fetchall()
    db.close()
    return render_template('favoris.html', favoris=favoris)

@app.route('/ajouter-favori/<int:produit_id>')
@login_required
def ajouter_favori(produit_id):
    db = get_db_connection()
    existe = db.execute(
        'SELECT id FROM favoris WHERE user_id = ? AND produit_id = ?',
        (session['id'], produit_id)
    ).fetchone()
    if not existe:
        db.execute('INSERT INTO favoris (user_id, produit_id) VALUES (?, ?)', (session['id'], produit_id))
        db.commit()
        flash("Ajouté aux favoris !")
    else:
        flash("Déjà dans vos favoris.")
    db.close()
    return redirect(request.referrer or url_for('index'))

@app.route('/supprimer-favori/<int:produit_id>')
@login_required
def supprimer_favori(produit_id):
    db = get_db_connection()
    db.execute('DELETE FROM favoris WHERE user_id = ? AND produit_id = ?', (session['id'], produit_id))
    db.commit()
    db.close()
    return redirect(url_for('mes_favoris'))

# ============================================================
# MESSAGERIE
# ============================================================

@app.route('/chat')
@app.route('/chat/<int:destinataire_id>')
@login_required
def chat(destinataire_id=None):
    db = get_db_connection()
    uid = session['id']

    contacts = db.execute('''
        SELECT DISTINCT p.* FROM prestataires p 
        JOIN messages m ON (p.id = m.expediteur_id OR p.id = m.destinataire_id)
        WHERE (m.expediteur_id = ? OR m.destinataire_id = ?) AND p.id != ?
        ORDER BY p.nom
    ''', (uid, uid, uid)).fetchall()

    messages = []
    current_partner = None

    if destinataire_id:
        db.execute(
            'UPDATE messages SET lu = 1 WHERE destinataire_id = ? AND expediteur_id = ?',
            (uid, destinataire_id)
        )
        db.commit()
        messages = db.execute('''
            SELECT * FROM messages 
            WHERE (expediteur_id = ? AND destinataire_id = ?) OR (expediteur_id = ? AND destinataire_id = ?)
            ORDER BY date_envoi ASC
        ''', (uid, destinataire_id, destinataire_id, uid)).fetchall()
        current_partner = db.execute(
            'SELECT * FROM prestataires WHERE id = ?', (destinataire_id,)
        ).fetchone()

    db.close()
    return render_template('chat.html', contacts=contacts, messages=messages,
                           partner_id=destinataire_id, current_partner=current_partner)

@app.route('/envoyer-message/<int:destinataire_id>', methods=['POST'])
@login_required
def envoyer_message(destinataire_id):
    contenu = request.form.get('content', '').strip()
    if contenu:
        db = get_db_connection()
        db.execute(
            'INSERT INTO messages (expediteur_id, destinataire_id, contenu) VALUES (?, ?, ?)',
            (session['id'], destinataire_id, contenu)
        )
        db.commit()
        last_id = db.execute('SELECT last_insert_rowid() as lid').fetchone()['lid']
        last_msg = db.execute('SELECT * FROM messages WHERE id = ?', (last_id,)).fetchone()
        db.close()
        return jsonify({'status': 'success', 'message': {
            'id': last_msg['id'],
            'contenu': last_msg['contenu'],
            'date_envoi': last_msg['date_envoi'],
            'expediteur_id': last_msg['expediteur_id']
        }})
    return jsonify({'status': 'error', 'message': 'Message vide'}), 400

# ============================================================
# PAIEMENT / PREMIUM
# ============================================================

@app.route('/paiement', methods=['GET', 'POST'])
@login_required
def paiement():
    db = get_db_connection()
    user_id = session['id']
    user = db.execute('SELECT * FROM prestataires WHERE id = ?', (user_id,)).fetchone()

    if not user:
        return redirect(url_for('login'))

    if request.method == 'POST':
        file = request.files.get('preuve_paiement')
        if file and file.filename != '':
            filename = secure_filename(f"preuve_{user_id}_{int(datetime.datetime.now().timestamp())}_{file.filename}")
            file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
            db.execute('''
                INSERT INTO preuves_de_paiement (vendeur_id, image_path, statut_paiement)
                VALUES (?, ?, 'En attente de paiement')
            ''', (user_id, filename))
            db.commit()
            flash("Votre preuve de paiement a été envoyée. L'équipe validera votre compte sous 24h.")
            db.close()
            return redirect(url_for('mon_espace'))
        else:
            flash("Veuillez sélectionner un fichier.")

    db.close()
    return render_template('paiement.html', user=user)

@app.route('/activer-premium/<int:user_id>')
@admin_required
def activer_premium(user_id):
    date_fin = (datetime.datetime.now() + timedelta(days=30)).strftime('%Y-%m-%d %H:%M:%S')
    db = get_db_connection()
    db.execute(
        'UPDATE prestataires SET statut = "Premium", date_expiration_premium = ? WHERE id = ?',
        (date_fin, user_id)
    )
    db.commit()
    db.close()
    flash("Compte Premium activé pour 30 jours !")
    return redirect(url_for('admin_panel'))

# ============================================================
# AVIS / ÉVALUATIONS
# ============================================================

@app.route('/soumettre-avis/<int:vendeur_id>', methods=['POST'])
@login_required
def soumettre_avis(vendeur_id):
    if session['id'] == vendeur_id:
        flash("Vous ne pouvez pas noter votre propre profil !")
        return redirect(request.referrer or url_for('index'))

    note = request.form.get('note')
    commentaire = request.form.get('commentaire', '').strip()

    if not note or not note.isdigit() or not (1 <= int(note) <= 5):
        flash("Note invalide (doit être entre 1 et 5).")
        return redirect(request.referrer or url_for('index'))

    db = get_db_connection()
    # Vérifier si l'utilisateur a déjà noté ce vendeur
    deja_note = db.execute(
        'SELECT id FROM evaluations WHERE cible_id = ? AND auteur_id = ?',
        (vendeur_id, session['id'])
    ).fetchone()

    if deja_note:
        flash("Vous avez déjà donné un avis sur ce vendeur.")
    else:
        try:
            db.execute(
                'INSERT INTO evaluations (cible_id, auteur_id, note, commentaire) VALUES (?, ?, ?, ?)',
                (vendeur_id, session['id'], int(note), commentaire)
            )
            db.commit()
            flash("Merci ! Votre avis a été publié. ✨")
        except Exception as e:
            print(f"Erreur avis : {e}")
            flash("Erreur lors de l'envoi de l'avis.")
    db.close()
    return redirect(request.referrer or url_for('profil_vendeur', vendeur_id=vendeur_id))

# ============================================================
# PANEL ADMIN
# ============================================================

@app.route('/admin-panel')
@admin_required
def admin_panel():
    db = get_db_connection()
    users = db.execute('SELECT * FROM prestataires ORDER BY date_inscription DESC').fetchall()
    preuves = db.execute('''
        SELECT pp.*, p.nom as nom_vendeur, p.telephone 
        FROM preuves_de_paiement pp
        JOIN prestataires p ON pp.vendeur_id = p.id 
        WHERE pp.statut_paiement = 'En attente de paiement'
        ORDER BY pp.date_envoi DESC
    ''').fetchall()
    stats = {
        'total_users': db.execute('SELECT COUNT(*) as n FROM prestataires').fetchone()['n'],
        'total_premium': db.execute("SELECT COUNT(*) as n FROM prestataires WHERE statut = 'Premium'").fetchone()['n'],
        'total_produits': db.execute('SELECT COUNT(*) as n FROM produits').fetchone()['n'],
        'total_messages': db.execute('SELECT COUNT(*) as n FROM messages').fetchone()['n'],
    }
    db.close()
    return render_template('admin.html', users=users, preuves=preuves, stats=stats)

@app.route('/api/valider-preuve/<int:preuve_id>', methods=['POST'])
@admin_required
def api_valider_preuve(preuve_id):
    db = get_db_connection()
    try:
        preuve = db.execute('SELECT vendeur_id FROM preuves_de_paiement WHERE id = ?', (preuve_id,)).fetchone()
        if preuve:
            user_id = preuve['vendeur_id']
            date_fin = (datetime.datetime.now() + timedelta(days=30)).strftime('%Y-%m-%d %H:%M:%S')
            db.execute(
                'UPDATE prestataires SET statut = "Premium", date_expiration_premium = ? WHERE id = ?',
                (date_fin, user_id)
            )
            db.execute(
                'UPDATE preuves_de_paiement SET statut_paiement = "Payé" WHERE id = ?',
                (preuve_id,)
            )
            db.commit()
            return jsonify({"status": "success", "message": "Compte Premium activé pour 30 jours"}), 200
        return jsonify({"status": "error", "message": "Preuve introuvable"}), 404
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        db.close()

@app.route('/api/refuser-preuve/<int:preuve_id>', methods=['POST'])
@admin_required
def api_refuser_preuve(preuve_id):
    db = get_db_connection()
    try:
        db.execute(
            'UPDATE preuves_de_paiement SET statut_paiement = "Refusé" WHERE id = ?',
            (preuve_id,)
        )
        db.commit()
        return jsonify({"status": "success", "message": "Preuve refusée"}), 200
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        db.close()

@app.route('/admin/supprimer-user/<int:user_id>', methods=['POST'])
@admin_required
def supprimer_user(user_id):
    if user_id == session['id']:
        flash("Vous ne pouvez pas supprimer votre propre compte admin.")
        return redirect(url_for('admin_panel'))
    db = get_db_connection()
    db.execute('DELETE FROM prestataires WHERE id = ?', (user_id,))
    db.commit()
    db.close()
    flash("Utilisateur supprimé.")
    return redirect(url_for('admin_panel'))

@app.route('/admin/changer-role/<int:user_id>', methods=['POST'])
@admin_required
def changer_role(user_id):
    nouveau_role = request.form.get('role')
    if nouveau_role not in ['Client', 'Vendeur', 'Prestataire', 'Admin']:
        flash("Rôle invalide.")
        return redirect(url_for('admin_panel'))
    db = get_db_connection()
    db.execute('UPDATE prestataires SET role = ? WHERE id = ?', (nouveau_role, user_id))
    db.commit()
    db.close()
    flash(f"Rôle mis à jour.")
    return redirect(url_for('admin_panel'))

# ============================================================
# API PAIEMENT MOBILE (SIMULATION)
# ============================================================

@app.route('/api/om-pay', methods=['POST'])
@login_required
def orange_money_simulation():
    data = request.get_json()
    if not data or not data.get('amount'):
        return jsonify({"status": "error", "message": "Montant requis"}), 400
    # FIX: uuid4() retourne un objet UUID, pas une string
    transaction_id = f"PMT-{str(uuid.uuid4()).split('-')[0].upper()}"
    return jsonify({
        "status": "success",
        "message": "Paiement simulé avec succès.",
        "data": {"transaction_id": transaction_id, "amount": data.get('amount')}
    }), 200

# ============================================================
# ROUTE DE SETUP ADMIN (À DÉSACTIVER EN PRODUCTION)
# ============================================================

@app.route('/make-me-admin')
def make_me_admin():
    """Route temporaire pour créer le premier admin. Supprimer en production !"""
    db = sqlite3.connect('malipress.db')
    cursor = db.cursor()
    try:
        cursor.execute("UPDATE prestataires SET role = 'Admin' WHERE telephone = ?", ("63842081",))
        if cursor.rowcount > 0:
            db.commit()
            # Met à jour la session immédiatement sans obliger à re-login
            session['role'] = 'Admin'
            return "<h2 style='color:green;font-family:sans-serif'>✅ Succès ! Tu es Admin. <a href='/admin-panel'>→ Panel Admin</a><br><small style='color:red'>Pense à supprimer cette route !</small></h2>"
        else:
            return "<h2 style='color:red;font-family:sans-serif'>❌ Numéro 63842081 introuvable. Inscris-toi d'abord.</h2>"
    except Exception as e:
        return f"<h2>Erreur: {e}</h2>"
    finally:
        db.close()

# ============================================================
if __name__ == "__main__":
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
    init_db()
    app.run(host='0.0.0.0', port=5000, debug=True)
