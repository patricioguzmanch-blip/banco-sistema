import streamlit as st
import pandas as pd
from datetime import datetime
import pytz
import math
import unicodedata
import io
import os
import urllib.request
import calendar
from fpdf import FPDF
import psycopg2
import warnings
from PIL import Image, ImageDraw, ImageFont

warnings.filterwarnings('ignore', category=UserWarning)

# ==========================================
# 1. INICIALIZACIÓN DE PÁGINA Y SESIÓN
# ==========================================
st.set_page_config(page_title="Banco Familiar", layout="wide", page_icon="🏦")

if 'logged_in' not in st.session_state:
    st.session_state.update({
        'logged_in': False, 
        'username': None, 
        'rol': None, 
        'socio_id': None, 
        'display_name': None
    })

if 'db_initialized' not in st.session_state:
    st.session_state['db_initialized'] = False

# ==========================================
# 2. FUNCIONES DE UTILIDAD Y MATEMÁTICA FINANCIERA
# ==========================================
def get_guayaquil_time():
    tz = pytz.timezone('America/Guayaquil')
    return datetime.now(tz)

def clean_text(text):
    if not text: return ""
    text = str(text).upper()
    return ''.join(c for c in unicodedata.normalize('NFD', text) if unicodedata.category(c) != 'Mn')

def format_date(dt): return dt.strftime("%d/%m/%Y")
def format_datetime(dt): return dt.strftime("%d/%m/%Y %H:%M:%S")

def parse_date(date_str):
    try: return datetime.strptime(date_str, "%d/%m/%Y")
    except ValueError: return datetime.strptime(date_str, "%d/%m/%Y %H:%M:%S")

def add_months(sourcedate, months):
    month = sourcedate.month - 1 + months
    year = int(sourcedate.year + month // 12)
    month = month % 12 + 1
    day = min(sourcedate.day, calendar.monthrange(year, month)[1])
    return datetime(year, month, day).date()

def calcular_interes_pendiente(prestamo_id, capital_original, tipo_credito, fecha_otorgamiento_str, fecha_cobro_dt):
    fecha_otorg_dt = parse_date(fecha_otorgamiento_str)
    d_cobro = fecha_cobro_dt.date() if hasattr(fecha_cobro_dt, 'date') else fecha_cobro_dt
    d_otorg = fecha_otorg_dt.date() if hasattr(fecha_otorg_dt, 'date') else fecha_otorg_dt
    
    dias_transcurridos = (d_cobro - d_otorg).days
    if dias_transcurridos < 0: dias_transcurridos = 0
    
    meses_calendario = (d_cobro.year - d_otorg.year) * 12 + d_cobro.month - d_otorg.month
    if d_cobro.day < d_otorg.day: meses_calendario -= 1
    meses_calendario = max(0, meses_calendario)
    
    if tipo_credito == "ESPECIAL (0% INTERES)":
        return 0.0, 0
        
    meses_a_cobrar = 0
    if tipo_credito == "CORTO PLAZO (5 DIAS)":
        if dias_transcurridos <= 5: return 0.0, 0
        else: meses_a_cobrar = max(1, meses_calendario)
    else:
        meses_a_cobrar = max(1, meses_calendario)
        
    pagos_db = fetch_data("SELECT pago_capital, fecha FROM pagos WHERE prestamo_id = %s", (int(prestamo_id),))
    pagos = []
    if pagos_db:
        for p_cap, p_fecha_str in pagos_db:
            pagos.append({'cap': float(p_cap), 'fecha': parse_date(p_fecha_str).date()})
            
    interes_total_generado = 0.0
    
    for i in range(1, meses_a_cobrar + 1):
        fecha_aniv = add_months(d_otorg, i)
        cap_en_fecha = float(capital_original)
        for p in pagos:
            if p['fecha'] <= fecha_aniv:
                cap_en_fecha -= p['cap']
        
        if cap_en_fecha < 0: cap_en_fecha = 0.0
        interes_total_generado += (cap_en_fecha * 0.10)
        
    interes_pagado = run_query("SELECT SUM(pago_interes) FROM pagos WHERE prestamo_id = %s", (int(prestamo_id),), returning=True) or 0.0
    interes_pendiente = max(0.0, float(interes_total_generado) - float(interes_pagado))
    return float(interes_pendiente), int(meses_a_cobrar)

def obtener_limites_prestamo():
    t_dep = run_query("SELECT SUM(monto) FROM transacciones WHERE tipo = 'DEPOSITO'", returning=True) or 0.0
    t_ing_ex = run_query("SELECT SUM(monto) FROM flujo_extra WHERE tipo = 'INGRESO'", returning=True) or 0.0
    t_int_gan = run_query("SELECT SUM(pago_interes) FROM pagos", returning=True) or 0.0
    cap_pres = run_query("SELECT SUM(capital_original) FROM prestamos WHERE estado IN ('VIGENTE', 'PAGADO')", returning=True) or 0.0
    cap_dev = run_query("SELECT SUM(pago_capital) FROM pagos", returning=True) or 0.0
    cap_vigente = float(cap_pres) - float(cap_dev)
    
    base_calculo = float(t_dep) + float(t_ing_ex) + float(t_int_gan)
    limite_70 = base_calculo * 0.70
    reserva_30 = base_calculo * 0.30
    disponible = limite_70 - cap_vigente
    return max(0.0, float(disponible)), float(limite_70), float(cap_vigente), float(base_calculo), float(reserva_30)

# ==========================================
# 3. CONEXIÓN POSTGRESQL (NEON CLOUD)
# ==========================================
def get_db_connection():
    return psycopg2.connect(st.secrets["DATABASE_URL"])

def init_db():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS socios (id SERIAL PRIMARY KEY, cedula TEXT UNIQUE, nombres TEXT, apellidos TEXT, telefono TEXT, correo TEXT, fecha_registro TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS transacciones (id SERIAL PRIMARY KEY, socio_id INTEGER REFERENCES socios(id) ON DELETE CASCADE, tipo TEXT, monto REAL, fecha TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS prestamos (id SERIAL PRIMARY KEY, socio_id INTEGER REFERENCES socios(id) ON DELETE CASCADE, capital_original REAL, saldo_capital REAL, tipo_credito TEXT, estado TEXT, fecha_solicitud TEXT, fecha_otorgamiento TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS pagos (id SERIAL PRIMARY KEY, prestamo_id INTEGER REFERENCES prestamos(id) ON DELETE CASCADE, pago_capital REAL, pago_interes REAL, fecha TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS flujo_extra (id SERIAL PRIMARY KEY, tipo TEXT, categoria TEXT, monto REAL, descripcion TEXT, fecha TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS usuarios (id SERIAL PRIMARY KEY, username TEXT UNIQUE, password TEXT, rol TEXT, socio_id INTEGER REFERENCES socios(id) ON DELETE CASCADE)''')
    c.execute('''CREATE TABLE IF NOT EXISTS bitacora (id SERIAL PRIMARY KEY, usuario TEXT, accion TEXT, detalle TEXT, fecha TEXT)''')
    c.execute("SELECT * FROM usuarios WHERE username='ADMIN'")
    if not c.fetchone():
        c.execute("INSERT INTO usuarios (username, password, rol) VALUES ('ADMIN', 'ADMIN', 'Administrador')")
    conn.commit()
    conn.close()

if not st.session_state['db_initialized']:
    try:
        init_db()
        st.session_state['db_initialized'] = True
    except Exception as e:
        st.error(f"Falla de conexión con la base de datos: {e}")
        st.stop()

def run_query(query, params=(), returning=False):
    conn = get_db_connection()
    c = conn.cursor()
    query = query.replace('?', '%s')
    is_insert = query.strip().upper().startswith("INSERT")
    if is_insert and "RETURNING" not in query.upper():
        query += " RETURNING id"
    c.execute(query, params)
    if is_insert:
        inserted_id = c.fetchone()[0]
        conn.commit(); conn.close()
        return inserted_id
    if returning:
        result = c.fetchone()
        conn.commit(); conn.close()
        return result[0] if result else None
    conn.commit(); conn.close()
    return None

def fetch_data(query, params=()):
    conn = get_db_connection()
    c = conn.cursor()
    query = query.replace('?', '%s')
    c.execute(query, params)
    data = c.fetchall()
    conn.close()
    return data

def get_dataframe(query, params=()):
    conn = get_db_connection()
    query = query.replace('?', '%s')
    df = pd.read_sql_query(query, conn, params=params)
    conn.close()
    return df

def registrar_bitacora(accion, detalle):
    usr = st.session_state.get('username', 'SISTEMA')
    fecha_hora = format_datetime(get_guayaquil_time())
    run_query("INSERT INTO bitacora (usuario, accion, detalle, fecha) VALUES (?,?,?,?)", (usr, clean_text(accion), clean_text(detalle), fecha_hora))

# ==========================================
# 4. COMPROBANTES Y GENERACIÓN DE IMÁGENES
# ==========================================
def cargar_fuente(tamanio, negrita=False):
    nombre_archivo = "Roboto-Bold.ttf" if negrita else "Roboto-Regular.ttf"
    if not os.path.exists(nombre_archivo):
        try:
            if negrita: url = "https://github.com/googlefonts/roboto/raw/main/src/hinted/Roboto-Bold.ttf"
            else: url = "https://github.com/googlefonts/roboto/raw/main/src/hinted/Roboto-Regular.ttf"
            urllib.request.urlretrieve(url, nombre_archivo)
        except: pass 
    try: return ImageFont.truetype(nombre_archivo, tamanio)
    except: return ImageFont.load_default()

def mostrar_tarjeta_estetica(icono, titulo, valor, color_fondo, color_borde, color_texto, tamano_fuente="24px"):
    """Función para crear tarjetas visuales (Cards) con HTML/CSS"""
    st.markdown(f"""
    <div style="background-color: {color_fondo}; padding: 18px; border-radius: 12px; 
                box-shadow: 0 4px 6px rgba(0,0,0,0.06); border-left: 6px solid {color_borde}; 
                margin-bottom: 15px; text-align: center; height: 100%;">
        <p style="margin: 0; font-size: 13px; color: #555; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;">{icono} {titulo}</p>
        <h3 style="margin: 8px 0 0 0; color: {color_texto}; font-size: {tamano_fuente}; font-weight: 800;">${valor:,.2f}</h3>
    </div>
    """, unsafe_allow_html=True)

def generar_voucher_imagen(titulo, num_ref, socio_nombre, socio_cedula, detalles):
    alto = 540 + (len(detalles) * 75)
    logo_img = None
    logo_height = 0
    if os.path.exists("logo_banco.png"):
        try:
            logo_img = Image.open("logo_banco.png").convert("RGBA")
            logo_img.thumbnail((180, 180))
            logo_height = logo_img.height + 30
            alto += logo_height
        except: pass
            
    img = Image.new('RGB', (800, alto), color='#F8F5EE')
    d = ImageDraw.Draw(img)
    
    f_title = cargar_fuente(42, True)
    f_sub = cargar_fuente(28, False)
    f_bold = cargar_fuente(32, True)
    f_text = cargar_fuente(30, False)
    f_small = cargar_fuente(22, False)

    def get_text_width(text, font):
        try: return d.textlength(text, font=font)
        except: return 10

    def draw_centered(y, text, font, fill):
        w = get_text_width(text, font)
        x = (800 - w) / 2
        d.text((x, y), text, font=font, fill=fill)

    y_pos = 50
    if logo_img:
        logo_x = int((800 - logo_img.width) / 2)
        img.paste(logo_img, (logo_x, y_pos), mask=logo_img)
        y_pos += logo_height
        
    draw_centered(y_pos, "BANCO FAMILIA GUZMAN", f_title, '#091D3E')
    y_pos += 65
    draw_centered(y_pos, titulo, f_bold, '#122B4D')
    y_pos += 55
    draw_centered(y_pos, f"REF: {num_ref}", f_small, '#555555')
    y_pos += 35
    draw_centered(y_pos, f"FECHA: {format_datetime(get_guayaquil_time())}", f_small, '#555555')
    
    y_pos += 50
    d.line([(50, y_pos), (750, y_pos)], fill='#CCCCCC', width=3)
    
    y_pos += 40
    d.text((50, y_pos), "DATOS DEL SOCIO:", font=f_bold, fill='#091D3E')
    n_corto = socio_nombre[:35] + "..." if len(socio_nombre) > 35 else socio_nombre
    y_pos += 50
    d.text((50, y_pos), n_corto, font=f_text, fill='#333333')
    y_pos += 40
    d.text((50, y_pos), f"C.I.: {socio_cedula}", font=f_small, fill='#555555')
    
    y_pos += 65
    d.line([(50, y_pos), (750, y_pos)], fill='#CCCCCC', width=3)
    
    y_pos += 45
    for key, val in detalles.items():
        is_total = "TOTAL" in key or "MONTO" in key or "ESTADO" in key or "SALDO" in key
        f_k = f_bold if is_total else f_sub
        f_v = f_title if is_total else f_text
        color = '#091D3E' if is_total else '#333333'
        
        d.text((50, y_pos), f"{key}:", font=f_k, fill='#555555')
        w_val = get_text_width(str(val), f_v)
        d.text((750 - w_val, y_pos), str(val), font=f_v, fill=color)
        y_pos += 70
    
    y_pos += 30
    d.line([(50, y_pos), (750, y_pos)], fill='#CCCCCC', width=3)
    draw_centered(y_pos + 45, "Gracias por su confianza", f_small, '#777777')
    
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()

def generar_imagen_dashboard(detalles):
    alto_filas = len(detalles) * 75
    alto_total = 380 + alto_filas + 100
    
    logo_img = None
    logo_height = 0
    if os.path.exists("logo_banco.png"):
        try:
            logo_img = Image.open("logo_banco.png").convert("RGBA")
            logo_img.thumbnail((160, 160))
            logo_height = logo_img.height + 20
            alto_total += logo_height
        except: pass

    img = Image.new('RGB', (900, alto_total), color='#F8F5EE')
    d = ImageDraw.Draw(img)

    f_title = cargar_fuente(42, True)
    f_sub = cargar_fuente(24, False)
    f_bold = cargar_fuente(30, True)
    f_text = cargar_fuente(28, False)
    f_small = cargar_fuente(20, False)

    def get_text_width(text, font):
        try: return d.textlength(text, font=font)
        except: return 10

    def draw_centered(y, text, font, fill):
        w = get_text_width(text, font)
        x = (900 - w) / 2
        d.text((x, y), text, font=font, fill=fill)

    y_pos = 40
    if logo_img:
        logo_x = int((900 - logo_img.width) / 2)
        img.paste(logo_img, (logo_x, y_pos), mask=logo_img)
        y_pos += logo_height

    draw_centered(y_pos, "BANCO FAMILIA GUZMAN", f_title, '#091D3E')
    y_pos += 55
    draw_centered(y_pos, "ESTADO DE RESULTADOS Y CAJA", f_bold, '#122B4D')
    y_pos += 45
    draw_centered(y_pos, f"FECHA DE CORTE: {format_datetime(get_guayaquil_time())}", f_sub, '#555555')
    
    y_pos += 60
    
    for index, (key, val) in enumerate(detalles.items()):
        is_header = (val == "")
        is_main = "TOTAL" in key or "SALDO NETO" in key
        
        if "SALDO NETO EN CAJA" in key:
            bg_color = "#1565C0"; text_color = "#FFFFFF"; font_k = f_bold; font_v = f_bold
        elif is_header:
            bg_color = "#122B4D"; text_color = "#FFFFFF"; font_k = f_bold; font_v = f_bold
        elif is_main:
            bg_color = "#E2E8F0"; text_color = "#091D3E"; font_k = f_bold; font_v = f_bold
        else:
            bg_color = "#FFFFFF" if index % 2 == 0 else "#F0F4F8"
            text_color = "#333333"; font_k = f_text; font_v = f_text

        d.rectangle([50, y_pos, 850, y_pos + 70], fill=bg_color, outline="#CCCCCC", width=1)
        d.text((70, y_pos + 18), key, font=font_k, fill=text_color)
        
        if not is_header:
            w_val = get_text_width(str(val), font_v)
            d.text((830 - w_val, y_pos + 18), str(val), font=font_v, fill=text_color)
        
        y_pos += 70

    y_pos += 40
    draw_centered(y_pos, "Generado automáticamente por el Sistema Central", f_small, '#777777')
    
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()

def generar_imagen_reporte_vigentes(reporte_data, total_cap, total_int):
    alto_filas = len(reporte_data) * 80
    alto_total = 400 + alto_filas + 280
    
    img = Image.new('RGB', (900, alto_total), color='#F8F5EE')
    d = ImageDraw.Draw(img)

    f_title = cargar_fuente(46, True); f_sub = cargar_fuente(28, False)
    f_bold = cargar_fuente(34, True); f_text = cargar_fuente(32, False); f_small = cargar_fuente(22, False)

    def get_text_width(text, font):
        try: return d.textlength(text, font=font)
        except: return 10
    def draw_centered(y, text, font, fill):
        w = get_text_width(text, font)
        x = (900 - w) / 2
        d.text((x, y), text, font=font, fill=fill)

    y_pos = 50
    draw_centered(y_pos, "BANCO FAMILIA GUZMAN", f_title, '#091D3E')
    y_pos += 65
    draw_centered(y_pos, "REPORTE DE CRÉDITOS VIGENTES", f_bold, '#122B4D')
    y_pos += 55
    draw_centered(y_pos, f"FECHA DE CORTE: {format_datetime(get_guayaquil_time())}", f_sub, '#555555')
    
    y_pos += 75
    d.rectangle([50, y_pos, 850, y_pos + 65], fill='#122B4D')
    d.text((70, y_pos + 18), "SOCIO Y MESES", font=f_bold, fill='#FFFFFF')
    w_monto = get_text_width("DEUDA TOTAL", f_bold)
    d.text((830 - w_monto, y_pos + 18), "DEUDA TOTAL", font=f_bold, fill='#FFFFFF')
    y_pos += 65

    for index, row in enumerate(reporte_data):
        bg_color = "#FFFFFF" if index % 2 == 0 else "#F0F4F8"
        d.rectangle([50, y_pos, 850, y_pos + 80], fill=bg_color, outline="#CCCCCC", width=1)
        socio_str = f"{row['SOCIO'][:25]} ({row['MESES']}m)"
        val_str = f"${row['TOTAL ESPERADO']:,.2f}"
        d.text((70, y_pos + 22), socio_str, font=f_text, fill="#333333")
        w_val = get_text_width(val_str, f_text)
        d.text((830 - w_val, y_pos + 22), val_str, font=f_text, fill="#333333")
        y_pos += 80

    y_pos += 20
    d.rectangle([50, y_pos, 850, y_pos + 65], fill='#E2E8F0', outline="#CCCCCC", width=1)
    d.text((70, y_pos + 18), "TOTAL CAPITAL VIGENTE", font=f_bold, fill='#091D3E')
    w_val = get_text_width(f"${total_cap:,.2f}", f_bold)
    d.text((830 - w_val, y_pos + 18), f"${total_cap:,.2f}", font=f_bold, fill='#091D3E')
    y_pos += 65

    d.rectangle([50, y_pos, 850, y_pos + 65], fill='#E2E8F0', outline="#CCCCCC", width=1)
    d.text((70, y_pos + 18), "TOTAL INTERESES POR COBRAR", font=f_bold, fill='#091D3E')
    w_val = get_text_width(f"${total_int:,.2f}", f_bold)
    d.text((830 - w_val, y_pos + 18), f"${total_int:,.2f}", font=f_bold, fill='#091D3E')
    y_pos += 65

    d.rectangle([50, y_pos, 850, y_pos + 65], fill='#1F4E78', outline="#CCCCCC", width=1)
    d.text((70, y_pos + 18), "GRAN TOTAL ESPERADO", font=f_bold, fill='#FFFFFF')
    w_val = get_text_width(f"${(total_cap + total_int):,.2f}", f_bold)
    d.text((830 - w_val, y_pos + 18), f"${(total_cap + total_int):,.2f}", font=f_bold, fill='#FFFFFF')
    
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()

class ResumenPDF(FPDF):
    def header(self):
        if os.path.exists('logo_banco.png'):
            self.image('logo_banco.png', 10, 8, w=28)
        self.set_y(15)
        self.set_font('Arial', 'B', 20)
        self.set_text_color(31, 78, 120)
        self.cell(0, 10, clean_text("Banco de la Familia Guzman"), ln=True, align='C')
        self.set_draw_color(31, 78, 120)
        self.set_line_width(0.8)
        self.line(10, 42, 200, 42)
        self.set_y(47)

def mostrar_preview_y_botones(img_bytes, file_name, prefix_key):
    st.markdown("<br>", unsafe_allow_html=True)
    col_img1, col_img2, col_img3 = st.columns([1, 2, 1])
    with col_img2:
        st.image(img_bytes, use_container_width=True)
        st.download_button(
            label="📥 DESCARGAR IMAGEN", 
            data=img_bytes, 
            file_name=file_name, 
            mime="image/png", 
            type="primary", 
            use_container_width=True, 
            key=f"dl_{prefix_key}"
        )
        st.markdown("<p style='text-align: center; font-size: 13px; color: #7388A3; margin-top: 5px;'>💡 Descarga la imagen en tu dispositivo para enviarla por WhatsApp.</p>", unsafe_allow_html=True)

# ==========================================
# 5. INTERFAZ DE LOGIN
# ==========================================
if not st.session_state['logged_in']:
    st.markdown("""
    <style>
        .stApp { background: linear-gradient(135deg, #091D3E 0%, #030B18 100%) !important; }
        header { display: none !important; }
        .block-container { padding-top: 5vh !important; padding-bottom: 0 !important; max-width: 100% !important; }
        
        div[data-testid="stForm"] {
            background-color: #F8F5EE !important;
            padding: 25px 25px 20px 25px !important;
            border-radius: 15px !important;
            box-shadow: 0px 10px 40px rgba(0,0,0,0.7) !important;
            border: none !important;
        }
        
        div[data-testid="stForm"] p, div[data-testid="stForm"] label {
            color: #091D3E !important;
            font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif !important;
        }
        div[data-testid="stForm"] .stTextInput { margin-bottom: -10px !important; }
        
        input {
            background-color: #FFFFFF !important; border: 1px solid #D6D2C4 !important;
            border-radius: 6px !important; color: #091D3E !important;
            padding-left: 10px !important; font-size: 14px !important;
        }

        /* DISEÑO LIMPIO Y NATIVO PARA BOTONES */
        div[data-testid="stFormSubmitButton"] > button[kind="primary"] {
            background-color: #122B4D !important;
            color: #FFFFFF !important;
            border-radius: 8px !important;
            border: none !important;
            font-weight: bold !important;
            margin-top: 10px !important;
        }
        div[data-testid="stFormSubmitButton"] > button[kind="primary"]:hover {
            background-color: #1C447A !important;
        }
        div[data-testid="stFormSubmitButton"] > button[kind="secondary"] {
            background-color: transparent !important;
            color: #1A5632 !important;
            border: none !important;
            font-weight: normal !important;
            box-shadow: none !important;
        }
        div[data-testid="stFormSubmitButton"] > button[kind="secondary"]:hover {
            text-decoration: underline !important;
            color: #122B4D !important;
        }

        @media (max-width: 768px) {
            .block-container { padding-top: 2rem !important; }
            div[data-testid="stForm"] { padding: 25px 20px 20px 20px !important; }
        }
    </style>
    """, unsafe_allow_html=True)

    col1, col2, col3 = st.columns([1.5, 1, 1.5])
    
    with col2:
        if st.session_state.get('show_reset', False):
            with st.form("reset_form"):
                st.markdown("<h3 style='text-align: center; color: #091D3E !important; margin-top: 0; margin-bottom: 5px;'>🔄 Nueva Contraseña</h3>", unsafe_allow_html=True)
                st.markdown("<p style='text-align: center; font-size: 13px; line-height: 1.2;'>Solo disponible para <b>Socios</b> registrados. Ingrese su cédula.</p>", unsafe_allow_html=True)
                
                ced_input = st.text_input("👤 Número de Cédula")
                pwd_new = st.text_input("🔒 Nueva Contraseña", type="password")
                
                btn_save = st.form_submit_button("Guardar Contraseña", type="primary", use_container_width=True)
                btn_back = st.form_submit_button("Volver al Inicio", type="secondary", use_container_width=True)
                
                if btn_back:
                    st.session_state['show_reset'] = False
                    st.rerun()
                    
                if btn_save:
                    c_ced = clean_text(ced_input)
                    c_pwd = clean_text(pwd_new)
                    if c_ced and c_pwd:
                        user_data = fetch_data("SELECT id FROM usuarios WHERE username=%s AND rol='SOCIO'", (c_ced,))
                        if user_data:
                            run_query("UPDATE usuarios SET password=%s WHERE id=%s", (c_pwd, user_data[0][0]))
                            registrar_bitacora("RECUPERACION CLAVE", f"El socio CI {c_ced} actualizó su contraseña.")
                            st.success("✅ ¡Clave actualizada!")
                        else: st.error("❌ La cédula no existe o no es Socio.")
                    else: st.warning("⚠️ Llene ambos campos.")

        else:
            with st.form("login_form"):
                if os.path.exists("logo_banco.png"):
                    col_l1, col_l2, col_l3 = st.columns([1, 3.5, 1])
                    with col_l2: st.image("logo_banco.png", use_container_width=True)
                else:
                    st.markdown("<h2 style='text-align: center; color: #091D3E !important; margin-top: 0; margin-bottom: 10px;'>🏦 Banco Familiar</h2>", unsafe_allow_html=True)
                
                user_input = st.text_input("👤 Nombre de Usuario")
                pwd_input = st.text_input("🔒 Contraseña", type="password")
                
                st.checkbox("Recordarme")
                
                submit_btn = st.form_submit_button("Iniciar Sesión", type="primary", use_container_width=True)
                forgot_btn = st.form_submit_button("¿Olvidó su contraseña?", type="secondary", use_container_width=True)
                
                if forgot_btn:
                    st.session_state['show_reset'] = True
                    st.rerun()
                
                if submit_btn:
                    user_clean = clean_text(user_input)
                    pwd_clean = clean_text(pwd_input)
                    usuario_db = fetch_data("SELECT id, rol, socio_id FROM usuarios WHERE username=%s AND password=%s", (user_clean, pwd_clean))
                    if usuario_db:
                        u_rol = usuario_db[0][1]
                        u_socio_id = usuario_db[0][2]
                        d_name = user_clean
                        if u_rol == 'SOCIO' and u_socio_id:
                            s_data = fetch_data("SELECT nombres FROM socios WHERE id=%s", (int(u_socio_id),))
                            if s_data:
                                nombres_partes = str(s_data[0][0]).split()
                                d_name = " ".join(nombres_partes[:2]).title()
                        else: d_name = "Administrador"

                        st.session_state.update({'logged_in': True, 'username': user_clean, 'rol': u_rol, 'socio_id': u_socio_id, 'display_name': d_name})
                        registrar_bitacora("INICIO DE SESION", f"Acceso exitoso al sistema como {u_rol}")
                        st.rerun()
                    else: st.error("Credenciales incorrectas.")
                
        st.markdown("""
        <div style='text-align: center; margin-top: 15px; color: #7388A3; font-size: 11px; font-family: sans-serif;'>
            © 2026 Banco de la Familia Guzmán.<br>
            Desarrollado por <b>Patricio Guzmán</b>
        </div>
        """, unsafe_allow_html=True)
    st.stop()

# ==========================================
# 6. ENTORNO INTERNO DEL BANCO
# ==========================================
st.markdown("""
<style>
    html, body, [class*="css"] { font-family: 'Segoe UI', Roboto, Helvetica, Arial, sans-serif !important; }
    .stApp { background: #F0F4F8 !important; overflow: auto !important; }
    h1 { color: #091D3E !important; font-size: 26px !important; font-weight: 700 !important; margin-bottom: 20px !important;}
    h2 { color: #122B4D !important; font-size: 20px !important; font-weight: 600 !important; margin-bottom: 15px !important;}
    h3 { color: #1F4E78 !important; font-size: 16px !important; font-weight: 600 !important; }
    
    div[data-testid="metric-container"], div[data-testid="stForm"] { 
        background-color: #FFFFFF !important; border: 1px solid #E2E8F0 !important; 
        padding: 15px 20px !important; border-radius: 12px !important; box-shadow: 0px 4px 10px rgba(0,0,0,0.03) !important;
    }

    div.stButton > button:first-child { 
        background-color: #122B4D !important; color: #FFFFFF !important; border: none !important; 
        font-weight: 600 !important; border-radius: 8px !important; padding: 8px 15px !important;
        font-size: 14px !important; transition: all 0.3s ease !important;
    }
    div.stButton > button:first-child:hover { background-color: #1C447A !important; transform: translateY(-1px); box-shadow: 0px 4px 10px rgba(0,0,0,0.15) !important; }

    [data-testid="stSidebar"] { background-color: #F8F5EE !important; border-right: 1px solid #D6D2C4 !important; }
    [data-testid="stSidebar"] img { max-width: 180px !important; margin: 0 auto !important; display: block; background-color: transparent !important; padding-bottom: 15px; }
    [data-testid="stSidebar"] { overflow: hidden !important; }
    [data-testid="stSidebarNav"] { overflow-y: hidden !important; }

    @media (max-width: 768px) {
        .block-container { padding: 1.5rem 1rem !important; }
        h1 { font-size: 22px !important; }
        h2 { font-size: 18px !important; }
        [data-testid="stSidebar"] { width: 100% !important; }
        [data-testid="stTabs"] { width: 100% !important; }
        div.stButton > button:first-child { width: 100% !important; margin-bottom: 10px !important; padding: 12px 15px !important;}
        [data-testid="stDataFrame"] { width: 100% !important; overflow-x: auto; }
    }
</style>
""", unsafe_allow_html=True)

if os.path.exists("logo_banco.png"): st.sidebar.image("logo_banco.png")

hoy_str = format_date(get_guayaquil_time())
hora = get_guayaquil_time().hour

if hora < 12: saludo_tiempo = "Buenos días"
elif hora < 18: saludo_tiempo = "Buenas tardes"
else: saludo_tiempo = "Buenas noches"

nombre_pantalla = st.session_state.get('display_name', 'Usuario')

st.sidebar.markdown(f"""
<div style='text-align: center; margin-bottom: 15px;'>
    <h3 style='color: #091D3E; font-size: 18px; margin-bottom: 2px; font-weight: 700;'>👋 {saludo_tiempo},<br>{nombre_pantalla}</h3>
    <p style='font-size: 12px; color: #7388A3; margin-top: 0; font-weight: 600; letter-spacing: 1px;'>ROL: {clean_text(st.session_state['rol'])}</p>
</div>
""", unsafe_allow_html=True)

st.sidebar.divider()

if st.session_state['rol'] == 'Administrador':
    menu = st.sidebar.radio("NAVEGACIÓN", ["🏢 INICIO Y DASHBOARD", "👥 SOCIOS", "💵 DEPÓSITOS Y RETIROS", "🤝 CRÉDITOS", "📊 INGRESOS Y EGRESOS", "🖨️ REIMPRESIÓN", "⚙️ CONFIGURACIÓN", "📖 AUDITORÍA"])
    if st.sidebar.button("CERRAR SESIÓN"):
        registrar_bitacora("CIERRE DE SESION", "El usuario salió del sistema")
        st.session_state.clear(); st.rerun()

    if menu == "🏢 INICIO Y DASHBOARD":
        st.header("RESUMEN FINANCIERO DEL BANCO")
        
        # 1. CALCULAMOS TODOS LOS VALORES
        t_dep = run_query("SELECT SUM(monto) FROM transacciones WHERE tipo = 'DEPOSITO'", returning=True) or 0.0
        t_ret = run_query("SELECT SUM(monto) FROM transacciones WHERE tipo = 'RETIRO'", returning=True) or 0.0
        t_ing_ex = run_query("SELECT SUM(monto) FROM flujo_extra WHERE tipo = 'INGRESO'", returning=True) or 0.0
        t_egr_ex = run_query("SELECT SUM(monto) FROM flujo_extra WHERE tipo = 'EGRESO'", returning=True) or 0.0
        t_int_gan = run_query("SELECT SUM(pago_interes) FROM pagos", returning=True) or 0.0
        
        disponible, limite_70, cap_vigente, base_calculo, reserva_30 = obtener_limites_prestamo()
        
        total_ingresos = float(t_dep) + float(t_ing_ex) + float(t_int_gan)
        total_egresos = float(t_ret) + float(t_egr_ex)
        saldo_caja = total_ingresos - total_egresos - float(cap_vigente)

        # ==========================================
        # DISEÑO DEL NUEVO DASHBOARD ATRACTIVO
        # ==========================================
        
        # SECCIÓN 1: INGRESOS
        st.markdown("<h3 style='color:#1B5E20; margin-top:0;'>🟢 1. RESUMEN DE INGRESOS</h3>", unsafe_allow_html=True)
        mostrar_tarjeta_estetica("💰", "TOTAL INGRESOS DEL SISTEMA", total_ingresos, "#E8F5E9", "#2E7D32", "#1B5E20", "28px")
        
        c1, c2, c3 = st.columns(3)
        with c1: mostrar_tarjeta_estetica("📥", "TOTAL DEPÓSITOS", t_dep, "#F1F8E9", "#7CB342", "#33691E", "22px")
        with c2: mostrar_tarjeta_estetica("➕", "INGRESOS EXTRAS", t_ing_ex, "#F1F8E9", "#7CB342", "#33691E", "22px")
        with c3: mostrar_tarjeta_estetica("📈", "INTERESES GANADOS", t_int_gan, "#F1F8E9", "#7CB342", "#33691E", "22px")
        
        st.write("<br>", unsafe_allow_html=True)
        
        # SECCIÓN 2: EGRESOS
        st.markdown("<h3 style='color:#B71C1C;'>🔴 2. RESUMEN DE SALIDAS Y EGRESOS</h3>", unsafe_allow_html=True)
        mostrar_tarjeta_estetica("💸", "TOTAL EGRESOS DEL SISTEMA", total_egresos, "#FFEBEE", "#C62828", "#B71C1C", "28px")
        
        c4, c5 = st.columns(2)
        with c4: mostrar_tarjeta_estetica("📤", "RETIROS DE SOCIOS", t_ret, "#FFEBEE", "#E53935", "#B71C1C", "22px")
        with c5: mostrar_tarjeta_estetica("➖", "GASTOS EXTRAS", t_egr_ex, "#FFEBEE", "#E53935", "#B71C1C", "22px")
        
        st.write("<br>", unsafe_allow_html=True)

        # SECCIÓN 3: CAJA Y DISTRIBUCIÓN
        st.markdown("<h3 style='color:#0D47A1;'>🏦 3. CAJA Y DISTRIBUCIÓN DE CARTERA</h3>", unsafe_allow_html=True)
        mostrar_tarjeta_estetica("💎", "SALDO NETO EN CAJA (EFECTIVO FÍSICO)", saldo_caja, "#E3F2FD", "#1565C0", "#0D47A1", "34px")
        
        c6, c7, c8 = st.columns(3)
        with c6: mostrar_tarjeta_estetica("🤝", "CAPITAL PRESTADO (EN LA CALLE)", cap_vigente, "#FFF8E1", "#FFB300", "#FF8F00", "22px")
        with c7: mostrar_tarjeta_estetica("✅", "DISPONIBLE PARA PRESTAR (70%)", disponible, "#E8F5E9", "#2E7D32", "#1B5E20", "22px")
        with c8: mostrar_tarjeta_estetica("🔒", "DINERO BLOQUEADO (RESERVA 30%)", reserva_30, "#FCE4EC", "#D81B60", "#880E4F", "22px")
        
        st.write("---")
        
        # ==========================================
        # GENERACIÓN DE PDF E IMAGEN (ACTUALIZADOS)
        # ==========================================
        def crear_pdf_resumen():
            pdf = ResumenPDF()
            pdf.add_page()
            pdf.set_font("Arial", 'B', 14); pdf.set_text_color(80, 80, 80)
            pdf.cell(0, 10, clean_text("Estado de Resultados y Caja"), ln=True, align='C')
            pdf.set_font("Arial", '', 10); pdf.cell(0, 5, f"FECHA DE CORTE: {hoy_str}", ln=True, align='C'); pdf.ln(8)
            
            def add_row(label, value, fill_row, is_bold=False):
                if fill_row: pdf.set_fill_color(244, 248, 251)
                else: pdf.set_fill_color(255, 255, 255)
                pdf.set_text_color(51, 51, 51)
                if is_bold: pdf.set_font("Arial", 'B', 11)
                else: pdf.set_font("Arial", '', 11)
                pdf.cell(110, 10, label, border=1, fill=True)
                pdf.cell(45, 10, value, border=1, fill=True, ln=True, align='R')

            pdf.set_draw_color(226, 232, 240)
            
            # Seccion 1
            pdf.set_font("Arial", 'B', 12); pdf.set_text_color(27, 94, 32)
            pdf.cell(0, 10, "1. INGRESOS", ln=True)
            add_row("TOTAL INGRESOS:", f"${total_ingresos:,.2f}", True, True)
            add_row("   - Total Depositos", f"${t_dep:,.2f}", False)
            add_row("   - Ingresos Extras", f"${t_ing_ex:,.2f}", False)
            add_row("   - Intereses Ganados", f"${t_int_gan:,.2f}", False)
            
            pdf.ln(3)
            # Seccion 2
            pdf.set_font("Arial", 'B', 12); pdf.set_text_color(183, 28, 28)
            pdf.cell(0, 10, "2. SALIDAS Y EGRESOS", ln=True)
            add_row("TOTAL EGRESOS:", f"${total_egresos:,.2f}", True, True)
            add_row("   - Retiros de Socios", f"${t_ret:,.2f}", False)
            add_row("   - Gastos Extras", f"${t_egr_ex:,.2f}", False)
            
            pdf.ln(3)
            # Seccion 3
            pdf.set_font("Arial", 'B', 12); pdf.set_text_color(13, 71, 161)
            pdf.cell(0, 10, "3. DISTRIBUCION DE CARTERA", ln=True)
            add_row("Capital Prestado (En la calle):", f"${cap_vigente:,.2f}", False)
            add_row("Disponible para Prestar (Limite 70%):", f"${disponible:,.2f}", False)
            add_row("Dinero Bloqueado (Reserva 30%):", f"${reserva_30:,.2f}", False)
            
            pdf.ln(6)
            pdf.set_fill_color(13, 71, 161); pdf.set_text_color(255, 255, 255); pdf.set_font("Arial", 'B', 14)
            pdf.cell(110, 12, "SALDO NETO EN CAJA (EFECTIVO):", border=0, fill=True)
            pdf.cell(45, 12, f"${saldo_caja:,.2f}", border=0, fill=True, ln=True, align='R')
            
            try: return pdf.output(dest='S').encode('latin1')
            except: return bytes(pdf.output())

        def crear_imagen_resumen():
            detalles_resumen = {
                "1. SECCIÓN DE INGRESOS": "",
                "TOTAL INGRESOS": f"${total_ingresos:,.2f}",
                "   ├ Depósitos": f"${t_dep:,.2f}",
                "   ├ Extras": f"${t_ing_ex:,.2f}",
                "   └ Intereses": f"${t_int_gan:,.2f}",
                "2. SECCIÓN DE EGRESOS": "",
                "TOTAL EGRESOS": f"${total_egresos:,.2f}",
                "   ├ Retiros": f"${t_ret:,.2f}",
                "   └ Gastos": f"${t_egr_ex:,.2f}",
                "3. CAJA Y CARTERA": "",
                "   ├ Capital Prestado": f"${cap_vigente:,.2f}",
                "   ├ Disponible (70%)": f"${disponible:,.2f}",
                "   └ Reserva Fija (30%)": f"${reserva_30:,.2f}",
                "SALDO NETO EN CAJA": f"${saldo_caja:,.2f}"
            }
            return generar_imagen_dashboard(detalles_resumen)

        col_dl1, col_dl2 = st.columns(2)
        with col_dl1:
            st.download_button("📄 EXPORTAR RESUMEN A PDF", data=crear_pdf_resumen(), file_name="RESUMEN_FINANCIERO.pdf", mime="application/pdf", use_container_width=True)
        with col_dl2:
            if st.button("👁️ Generar y Mostrar Resumen en Imagen", type="primary", use_container_width=True):
                st.session_state['resumen_img'] = crear_imagen_resumen()

        if 'resumen_img' in st.session_state:
            mostrar_preview_y_botones(st.session_state['resumen_img'], "RESUMEN_FINANCIERO.png", "resumen")

    elif menu == "👥 SOCIOS":
        st.header("GESTIÓN DE SOCIOS")
        tab1, tab2, tab3 = st.tabs(["LISTADO Y EXPORTACIÓN", "NUEVO SOCIO", "EDITAR / ELIMINAR"])
        with tab1:
            query_reporte = '''SELECT s.cedula as "CEDULA", s.nombres as "NOMBRES", s.apellidos as "APELLIDOS", COALESCE((SELECT SUM(monto) FROM transacciones WHERE socio_id = s.id AND tipo = 'DEPOSITO'), 0) - COALESCE((SELECT SUM(monto) FROM transacciones WHERE socio_id = s.id AND tipo = 'RETIRO'), 0) AS "SALDO CUENTA", CASE WHEN (SELECT COUNT(*) FROM prestamos WHERE socio_id = s.id AND estado = 'VIGENTE') > 0 THEN 'SI' ELSE 'NO' END AS "TIENE CREDITO" FROM socios s'''
            df_reporte = get_dataframe(query_reporte)
            st.dataframe(df_reporte, use_container_width=True)
            col_pdf, col_excel = st.columns(2)
            with col_excel:
                output = io.BytesIO()
                with pd.ExcelWriter(output, engine='openpyxl') as writer: df_reporte.to_excel(writer, index=False, sheet_name='SOCIOS')
                st.download_button("📊 EXPORTAR BASE EN EXCEL", data=output.getvalue(), file_name="REPORTE_SOCIOS.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            with col_pdf:
                def crear_pdf_socios():
                    pdf = ResumenPDF()
                    pdf.add_page()
                    pdf.set_font("Arial", 'B', 14); pdf.set_text_color(80, 80, 80)
                    pdf.cell(0, 10, clean_text("Reporte Oficial de Socios"), ln=True, align='C')
                    pdf.set_font("Arial", '', 10); pdf.cell(0, 5, f"FECHA: {hoy_str}", ln=True, align='C'); pdf.ln(5)
                    pdf.set_fill_color(31, 78, 120); pdf.set_text_color(255, 255, 255); pdf.set_draw_color(31, 78, 120); pdf.set_font("Arial", 'B', 10)
                    anchos = [30, 45, 45, 35, 30]
                    cabeceras = ["CEDULA", "NOMBRES", "APELLIDOS", "SALDO", "CREDITO"]
                    for i, h in enumerate(cabeceras): pdf.cell(anchos[i], 10, h, border=1, fill=True, align='C')
                    pdf.ln()
                    pdf.set_draw_color(226, 232, 240)
                    fill = False
                    for index, row in df_reporte.iterrows():
                        if fill: pdf.set_fill_color(244, 248, 251)
                        else: pdf.set_fill_color(255, 255, 255)
                        pdf.set_text_color(51, 51, 51); pdf.set_font("Arial", '', 9)
                        pdf.cell(anchos[0], 10, str(row['CEDULA']), border=1, fill=True, align='C')
                        pdf.cell(anchos[1], 10, str(row['NOMBRES'])[:20], border=1, fill=True)
                        pdf.cell(anchos[2], 10, str(row['APELLIDOS'])[:20], border=1, fill=True)
                        pdf.set_font("Arial", 'B', 9); pdf.set_text_color(31, 78, 120)
                        pdf.cell(anchos[3], 10, f"${row['SALDO CUENTA']:.2f}", border=1, fill=True, align='R')
                        pdf.set_text_color(51, 51, 51); pdf.set_font("Arial", '', 9)
                        pdf.cell(anchos[4], 10, str(row['TIENE CREDITO']), border=1, fill=True, align='C')
                        pdf.ln(); fill = not fill
                    try: return pdf.output(dest='S').encode('latin1')
                    except: return bytes(pdf.output())
                st.download_button("📄 GENERAR REPORTE EN PDF", data=crear_pdf_socios(), file_name="REPORTE_SOCIOS.pdf", mime="application/pdf")

        with tab2:
            with st.form("form_nuevo_socio", clear_on_submit=True):
                col_form1, col_form2 = st.columns(2)
                with col_form1: ced = st.text_input("NÚMERO DE CÉDULA"); nom = st.text_input("NOMBRES"); ape = st.text_input("APELLIDOS")
                with col_form2: tel = st.text_input("TELÉFONO"); correo = st.text_input("CORREO ELECTRÓNICO"); st.write("<br><br>", unsafe_allow_html=True); submit_socio = st.form_submit_button("REGISTRAR SOCIO")
                if submit_socio:
                    c_ced = clean_text(ced)
                    if c_ced:
                        try:
                            nuevo_id = run_query("INSERT INTO socios (cedula, nombres, apellidos, telefono, correo, fecha_registro) VALUES (%s,%s,%s,%s,%s,%s)", (c_ced, clean_text(nom), clean_text(ape), clean_text(tel), clean_text(correo), hoy_str))
                            run_query("INSERT INTO usuarios (username, password, rol, socio_id) VALUES (%s, %s, 'SOCIO', %s)", (c_ced, c_ced, int(nuevo_id)))
                            registrar_bitacora("NUEVO SOCIO", f"Registrado Socio: {clean_text(nom)} {clean_text(ape)} (CI: {c_ced})")
                            st.success("SOCIO REGISTRADO CON ÉXITO.")
                        except Exception: st.error("LA CÉDULA YA ESTÁ REGISTRADA O HUBO UN ERROR.")
                    else: st.error("LA CÉDULA ES OBLIGATORIA.")

        with tab3:
            lista_socios = get_dataframe("SELECT id, cedula, nombres, apellidos FROM socios")
            if not lista_socios.empty:
                socio_sel = st.selectbox("SELECCIONE UN SOCIO", lista_socios['id'].astype(str) + " - " + lista_socios['nombres'] + " " + lista_socios['apellidos'])
                id_sel = int(socio_sel.split(" - ")[0]); nom_sel = socio_sel.split(" - ")[1]
                datos_actuales = fetch_data("SELECT cedula, nombres, apellidos, telefono, correo FROM socios WHERE id=%s", (id_sel,))[0]
                with st.form("form_editar_socio"):
                    col_ed1, col_ed2 = st.columns(2)
                    with col_ed1: e_ced = st.text_input("CÉDULA", value=datos_actuales[0]); e_nom = st.text_input("NOMBRES", value=datos_actuales[1]); e_ape = st.text_input("APELLIDOS", value=datos_actuales[2])
                    with col_ed2: e_tel = st.text_input("TELÉFONO", value=datos_actuales[3]); e_correo = st.text_input("CORREO", value=datos_actuales[4]); st.write("<br><br>", unsafe_allow_html=True); btn_editar = st.form_submit_button("GUARDAR CAMBIOS")
                    if btn_editar:
                        run_query("UPDATE socios SET cedula=%s, nombres=%s, apellidos=%s, telefono=%s, correo=%s WHERE id=%s", (clean_text(e_ced), clean_text(e_nom), clean_text(e_ape), clean_text(e_tel), clean_text(e_correo), id_sel))
                        registrar_bitacora("EDITAR SOCIO", f"Actualizados datos del Socio ID: {id_sel}")
                        st.success("DATOS ACTUALIZADOS."); st.rerun()
                st.divider()
                if st.button("ELIMINAR SOCIO DEFINITIVAMENTE", type="primary"):
                    run_query("DELETE FROM usuarios WHERE socio_id = %s", (id_sel,)); run_query("DELETE FROM socios WHERE id = %s", (id_sel,))
                    registrar_bitacora("ELIMINAR SOCIO", f"Socio eliminado: {nom_sel} (ID: {id_sel})")
                    st.success("SOCIO ELIMINADO."); st.rerun()

    elif menu == "💵 DEPÓSITOS Y RETIROS":
        st.header("CAJAS - DEPÓSITOS Y RETIROS")
        socios = get_dataframe("SELECT id, nombres, apellidos FROM socios")
        if not socios.empty:
            socio_sel_str = st.selectbox(
                "🔍 BUSCAR Y SELECCIONAR SOCIO", 
                socios['id'].astype(str) + " - " + socios['nombres'] + " " + socios['apellidos'],
                index=None, placeholder="✍️ Clic aquí para escribir el nombre o cédula..."
            )
            
            if socio_sel_str:
                s_id = int(socio_sel_str.split(" - ")[0])
                nombre_socio = socio_sel_str.split(" - ")[1]
                
                st.markdown(f"**Últimos 5 movimientos de {nombre_socio}**")
                df_ultimos = get_dataframe("SELECT fecha as \"FECHA\", tipo as \"TIPO\", monto as \"MONTO\" FROM transacciones WHERE socio_id=%s ORDER BY id DESC LIMIT 5", (s_id,))
                if not df_ultimos.empty: st.dataframe(df_ultimos, use_container_width=True)
                else: st.info("No hay movimientos registrados.")
                st.markdown("---")

                with st.form("form_trx"):
                    col_tx1, col_tx2 = st.columns(2)
                    with col_tx1: tipo = st.radio("TIPO DE TRANSACCIÓN", ["DEPOSITO", "RETIRO"], horizontal=True)
                    with col_tx2: monto = st.number_input("MONTO DE LA TRANSACCIÓN ($)", min_value=0.01, step=10.0, value=None)
                    st.write("")
                    submit_tx = st.form_submit_button("PROCESAR TRANSACCIÓN", type="primary", use_container_width=True)
                    
                    if submit_tx:
                        if monto is None:
                            st.error("⚠️ Por favor, ingrese un monto válido.")
                        else:
                            tx_id = run_query("INSERT INTO transacciones (socio_id, tipo, monto, fecha) VALUES (%s,%s,%s,%s)", (s_id, clean_text(tipo), float(monto), hoy_str))
                            registrar_bitacora("TRANSACCION CAJA", f"{clean_text(tipo)} por ${monto:.2f} a cuenta del socio {nombre_socio}")
                            
                            cedula_socio = run_query("SELECT cedula FROM socios WHERE id=%s", (s_id,), returning=True)
                            img_bytes = generar_voucher_imagen("VOUCHER DE CAJA", f"TX-{tx_id}", nombre_socio, cedula_socio, {"MOVIMIENTO": clean_text(tipo), "MONTO PROCESADO": f"${monto:,.2f}", "ESTADO": "COMPLETADO"})
                            st.session_state['ultimo_recibo_tx'] = img_bytes
                            st.session_state['nombre_recibo_tx'] = f"Voucher_{clean_text(tipo)}_{s_id}.png"
                            st.success(f"EL {clean_text(tipo)} POR ${monto:,.2f} HA SIDO REGISTRADO EXITOSAMENTE.")
            
            if 'ultimo_recibo_tx' in st.session_state:
                mostrar_preview_y_botones(st.session_state['ultimo_recibo_tx'], st.session_state['nombre_recibo_tx'], "tx_caja")

    elif menu == "🤝 CRÉDITOS":
        st.header("GESTIÓN DE CRÉDITOS Y COBRANZAS")
        tab_solicitudes, tab_otorgar, tab_cobrar, tab_reporte = st.tabs(["REVISAR SOLICITUDES", "OTORGAR CRÉDITO DIRECTO", "COBRAR CUOTAS", "REPORTE DE VIGENTES"])
        
        with tab_solicitudes:
            solicitudes = get_dataframe('SELECT p.id, s.nombres, s.apellidos, p.capital_original as "CAPITAL_ORIGINAL", p.tipo_credito as "TIPO_CREDITO" FROM prestamos p JOIN socios s ON p.socio_id = s.id WHERE p.estado = \'SOLICITADO\'')
            if not solicitudes.empty:
                disponible_prestamos, _, _, _, _ = obtener_limites_prestamo()
                st.info(f"💰 **Fondos disponibles para nuevos créditos (Límite 70%):** ${disponible_prestamos:,.2f}")
                
                for _, row in solicitudes.iterrows():
                    row_id = int(row['id'])
                    st.info(f"**SOLICITUD PENDIENTE:** {row['nombres']} {row['apellidos']} solicita **${row['CAPITAL_ORIGINAL']}** bajo la modalidad **{row['TIPO_CREDITO']}**.")
                    col1, col2, col3 = st.columns([2, 1, 1])
                    with col1: f_otorga = st.date_input(f"FECHA DE OTORGAMIENTO (ID:{row_id})", value=get_guayaquil_time().date())
                    with col2: 
                        st.write("<br>", unsafe_allow_html=True)
                        if st.button("✅ APROBAR", key=f"apr_{row_id}", use_container_width=True):
                            if float(row['CAPITAL_ORIGINAL']) > disponible_prestamos:
                                st.error("❌ No puedes aprobar este crédito. Supera el límite del 70% del dinero disponible.")
                            else:
                                run_query("UPDATE prestamos SET estado='VIGENTE', fecha_otorgamiento=%s WHERE id=%s", (format_date(f_otorga), row_id))
                                registrar_bitacora("CREDITO APROBADO", f"Crédito ID {row_id} por ${row['CAPITAL_ORIGINAL']} a {row['nombres']} {row['apellidos']}")
                                st.rerun()
                    with col3:
                        st.write("<br>", unsafe_allow_html=True)
                        if st.button("❌ RECHAZAR", key=f"rec_{row_id}", use_container_width=True):
                            run_query("UPDATE prestamos SET estado='RECHAZADO' WHERE id=%s", (row_id,)); st.rerun()
                    st.write("---")
            else: st.info("No hay solicitudes pendientes en la bandeja de entrada.")

        with tab_otorgar:
            socios = get_dataframe("SELECT id, nombres, apellidos FROM socios")
            if not socios.empty:
                disponible_prestamos, _, _, _, _ = obtener_limites_prestamo()
                st.info(f"💰 **Fondos disponibles para nuevos créditos (Límite 70%):** ${disponible_prestamos:,.2f}")
                
                with st.form("form_credito_directo"):
                    col_cr1, col_cr2 = st.columns(2)
                    with col_cr1: 
                        socio_cred = st.selectbox(
                            "SOCIO BENEFICIARIO", 
                            socios['id'].astype(str) + " - " + socios['nombres'] + " " + socios['apellidos'],
                            index=None, placeholder="✍️ Buscar socio por nombre o cédula..."
                        )
                        capital = st.number_input("CAPITAL A PRESTAR ($)", min_value=1.0, step=100.0, value=None)
                    with col_cr2: 
                        tipo_cred = st.selectbox("TIPO DE CONDICIÓN", ["NORMAL (10% MENSUAL)", "CORTO PLAZO (5 DIAS)", "ESPECIAL (0% INTERES)"])
                        fecha_ot = st.date_input("FECHA DE OTORGAMIENTO", value=get_guayaquil_time().date())
                    
                    st.write(""); 
                    if st.form_submit_button("EMITIR CRÉDITO Y PASAR A VIGENTE", type="primary"):
                        if not socio_cred: st.error("⚠️ Debe seleccionar un socio beneficiario.")
                        elif capital is None: st.error("⚠️ Ingrese el monto del capital a prestar.")
                        elif float(capital) > disponible_prestamos:
                            st.error(f"❌ El monto solicitado (${capital:,.2f}) supera el límite de dinero prestable de ${disponible_prestamos:,.2f}.")
                        else:
                            s_id = int(socio_cred.split(" - ")[0])
                            nombre_socio = socio_cred.split(" - ")[1]
                            pr_id = run_query("INSERT INTO prestamos (socio_id, capital_original, saldo_capital, tipo_credito, estado, fecha_solicitud, fecha_otorgamiento) VALUES (%s,%s,%s,%s,%s,%s,%s)", (s_id, float(capital), float(capital), clean_text(tipo_cred), 'VIGENTE', hoy_str, format_date(fecha_ot)))
                            registrar_bitacora("CREDITO DIRECTO OTORGADO", f"Se otorgó ${capital} a {nombre_socio} bajo {tipo_cred}")
                            
                            cedula_socio = run_query("SELECT cedula FROM socios WHERE id=%s", (s_id,), returning=True)
                            img_bytes = generar_voucher_imagen("CREDITO OTORGADO", f"CR-{pr_id}", nombre_socio, cedula_socio, {"MODALIDAD": clean_text(tipo_cred), "CAPITAL ENTREGADO": f"${capital:,.2f}", "ESTADO": "VIGENTE"})
                            st.session_state['ultimo_recibo_cr'] = img_bytes
                            st.session_state['nombre_recibo_cr'] = f"Voucher_Credito_{s_id}.png"
                            st.success("CRÉDITO GENERADO E INGRESADO A LA CARTERA VIGENTE.")
                
                if 'ultimo_recibo_cr' in st.session_state:
                    mostrar_preview_y_botones(st.session_state['ultimo_recibo_cr'], st.session_state['nombre_recibo_cr'], "credito_nuevo")

        with tab_cobrar:
            prestamos_vig = get_dataframe('SELECT p.id, s.id as socio_id, s.cedula, s.nombres, s.apellidos, p.saldo_capital as "SALDO_CAPITAL", p.capital_original as "CAPITAL_ORIGINAL", p.fecha_otorgamiento as "FECHA_OTORGAMIENTO", p.tipo_credito as "TIPO_CREDITO" FROM prestamos p JOIN socios s ON p.socio_id = s.id WHERE p.estado = \'VIGENTE\'')
            if not prestamos_vig.empty:
                opciones = prestamos_vig['id'].astype(str) + " - " + prestamos_vig['nombres'] + " " + prestamos_vig['apellidos'] + " - Deuda de Capital: $" + prestamos_vig['SALDO_CAPITAL'].astype(str)
                p_sel_str = st.selectbox("BUSCAR PRÉSTAMO ACTIVO", opciones, index=None, placeholder="✍️ Buscar préstamo por socio...")
                
                if p_sel_str:
                    p_id = int(p_sel_str.split(" - ")[0])
                    p_data = prestamos_vig[prestamos_vig['id'] == p_id].iloc[0]
                    nombre_socio = f"{p_data['nombres']} {p_data['apellidos']}"
                    cedula_socio = p_data['cedula']
                    saldo_cap = float(p_data['SALDO_CAPITAL'])
                    
                    col_f1, col_f2 = st.columns([1, 2])
                    with col_f1:
                        fecha_cobro = st.date_input("FECHA DE PAGO", value=get_guayaquil_time().date(), key=f"fcobro_{p_id}")
                    interes_pendiente, meses_transcurridos = calcular_interes_pendiente(
                        p_id, p_data['CAPITAL_ORIGINAL'], p_data['TIPO_CREDITO'], p_data['FECHA_OTORGAMIENTO'], fecha_cobro
                    )
                    with col_f2:
                        st.info(f"📅 **FECHA ORIGINAL DEL CRÉDITO:** {p_data['FECHA_OTORGAMIENTO']} &nbsp;&nbsp;|&nbsp;&nbsp; ⏳ **MESES TRANSCURRIDOS:** {meses_transcurridos} mes(es)")
                    
                    total_deuda = saldo_cap + float(interes_pendiente)
                    st.warning(f"💰 **SALDO CAPITAL ACTUAL:** ${saldo_cap:,.2f} &nbsp;&nbsp;|&nbsp;&nbsp; 📈 **INTERÉS SUGERIDO GENERADO:** ${interes_pendiente:,.2f}")
                    st.markdown(f"<div style='background-color: #E2E8F0; padding: 15px; border-radius: 8px; text-align: center; margin-top: 10px; margin-bottom: 15px;'><h2 style='color: #1F4E78; margin: 0;'>DEUDA TOTAL CALCULADA: ${total_deuda:,.2f}</h2></div>", unsafe_allow_html=True)
                    
                    modalidad_cobro = st.selectbox(
                        "SELECCIONE MODALIDAD DE COBRO",
                        ["LIQUIDACIÓN TOTAL DEL CRÉDITO (CIERRE)", "ABONO PARCIAL A LA DEUDA"],
                        key=f"mod_cobro_{p_id}"
                    )
                    
                    if modalidad_cobro == "LIQUIDACIÓN TOTAL DEL CRÉDITO (CIERRE)":
                        with st.form(f"form_liquidacion_{p_id}"):
                            st.markdown("🔒 **Cierre de Crédito:** El capital se cobra al 100% y el interés es editable a su criterio.")
                            col_liq1, col_liq2 = st.columns(2)
                            with col_liq1:
                                st.number_input(
                                    "CAPITAL A COBRAR ($) [INAMOVIBLE]",
                                    value=saldo_cap,
                                    disabled=True,
                                    key=f"cap_liq_{p_id}"
                                )
                            with col_liq2:
                                interes_acordado = st.number_input(
                                    "INTERÉS A COBRAR ($) [SUGERIDO - EDITABLE]",
                                    min_value=0.0,
                                    step=1.0,
                                    value=float(round(interes_pendiente, 2)),
                                    key=f"int_liq_{p_id}"
                                )
                            
                            if st.form_submit_button("✅ LIQUIDAR Y CERRAR CRÉDITO DEFINITIVAMENTE", type="primary", use_container_width=True):
                                pago_cap = saldo_cap
                                pago_int = float(interes_acordado)
                                total_recibido = pago_cap + pago_int
                                
                                run_query("UPDATE prestamos SET saldo_capital = 0.0, estado = 'PAGADO' WHERE id = %s", (int(p_id),))
                                pago_id = run_query(
                                    "INSERT INTO pagos (prestamo_id, pago_capital, pago_interes, fecha) VALUES (%s,%s,%s,%s)",
                                    (int(p_id), float(pago_cap), float(pago_int), format_date(fecha_cobro))
                                )
                                registrar_bitacora(
                                    "LIQUIDACION DE CREDITO",
                                    f"Cierre total a {nombre_socio}: Capital ${pago_cap:,.2f} / Interés cobrado ${pago_int:,.2f} (Sugerido: ${interes_pendiente:,.2f})"
                                )
                                
                                img_bytes = generar_voucher_imagen("VOUCHER DE LIQUIDACIÓN", f"PG-{pago_id}", nombre_socio, cedula_socio, {
                                    "CONCEPTO": "LIQUIDACION TOTAL DE CREDITO",
                                    "TOTAL RECIBIDO": f"${total_recibido:,.2f}",
                                    "INTERÉS COBRADO": f"${pago_int:,.2f}",
                                    "CAPITAL CANCELADO": f"${pago_cap:,.2f}",
                                    "ESTADO DEL CREDITO": "PAGADO ($0.00)"
                                })
                                st.session_state['ultimo_recibo_pago'] = img_bytes
                                st.session_state['nombre_recibo_pago'] = f"Voucher_Liquidacion_{p_id}.png"
                                st.success(f"✅ ¡CRÉDITO LIQUIDADO EN SU TOTALIDAD! Total recibido: ${total_recibido:,.2f} (Capital: ${pago_cap:,.2f} + Interés: ${pago_int:,.2f}).")
                    
                    else:
                        with st.form(f"form_pago_{p_id}"):
                            st.markdown("📌 **Abono Parcial:** El sistema destinará el abono primero al interés acumulado y el sobrante directo al capital.")
                            monto_pago = st.number_input(
                                "MONTO DEL ABONO RECIBIDO ($)",
                                min_value=0.01,
                                step=10.0,
                                value=float(total_deuda),
                                key=f"abono_{p_id}"
                            )
                            
                            if st.form_submit_button("REGISTRAR ABONO Y DISTRIBUIR AUTOMÁTICAMENTE", type="primary", use_container_width=True):
                                if float(monto_pago) > float(total_deuda) + 0.01:
                                    st.error(f"❌ El monto ingresado (${monto_pago:,.2f}) es mayor a la deuda total del socio (${total_deuda:,.2f}).")
                                else:
                                    if float(monto_pago) <= float(interes_pendiente):
                                        pago_int = float(monto_pago)
                                        pago_cap = 0.0
                                    else:
                                        pago_int = float(interes_pendiente)
                                        pago_cap = float(monto_pago) - float(interes_pendiente)
                                        
                                    run_query("UPDATE prestamos SET saldo_capital = saldo_capital - %s WHERE id = %s", (float(pago_cap), int(p_id)))
                                    pago_id = run_query(
                                        "INSERT INTO pagos (prestamo_id, pago_capital, pago_interes, fecha) VALUES (%s,%s,%s,%s)",
                                        (int(p_id), float(pago_cap), float(pago_int), format_date(fecha_cobro))
                                    )
                                    registrar_bitacora("PAGO DE CREDITO", f"Cobro a {nombre_socio}: Capital ${pago_cap:,.2f} / Interés ${pago_int:,.2f}")
                                    
                                    nuevo_saldo = run_query("SELECT saldo_capital FROM prestamos WHERE id = %s", (int(p_id),), returning=True)
                                    
                                    img_bytes = generar_voucher_imagen("VOUCHER DE PAGO", f"PG-{pago_id}", nombre_socio, cedula_socio, {
                                        "CONCEPTO": "ABONO / PAGO DE CUOTA", 
                                        "MONTO RECIBIDO": f"${monto_pago:,.2f}", 
                                        "APLICADO A INTERÉS": f"${pago_int:,.2f}", 
                                        "ABONO AL CAPITAL": f"${pago_cap:,.2f}",
                                        "NUEVO SALDO CAPITAL": f"${float(nuevo_saldo):,.2f}"
                                    })
                                    st.session_state['ultimo_recibo_pago'] = img_bytes
                                    st.session_state['nombre_recibo_pago'] = f"Voucher_Pago_{p_id}.png"
                                    
                                    if float(nuevo_saldo) <= 0.01: 
                                        run_query("UPDATE prestamos SET saldo_capital = 0.0, estado = 'PAGADO' WHERE id = %s", (int(p_id),))
                                        st.success("✅ ¡EL CRÉDITO HA SIDO LIQUIDADO EN SU TOTALIDAD!")
                                    else: 
                                        st.success("✅ ABONO DISTRIBUIDO Y APLICADO CORRECTAMENTE.")
                            
            if 'ultimo_recibo_pago' in st.session_state:
                mostrar_preview_y_botones(st.session_state['ultimo_recibo_pago'], st.session_state['nombre_recibo_pago'], "cobro_cuota")
        
        with tab_reporte:
            st.write("### REPORTE OFICIAL DE CRÉDITOS VIGENTES")
            df_activos = get_dataframe('SELECT p.id, s.nombres, s.apellidos, p.saldo_capital as "SALDO_CAPITAL", p.capital_original as "CAPITAL_ORIGINAL", p.fecha_otorgamiento as "FECHA_OTORGAMIENTO", p.tipo_credito as "TIPO_CREDITO" FROM prestamos p JOIN socios s ON p.socio_id = s.id WHERE p.estado = \'VIGENTE\'')
            
            if not df_activos.empty:
                reporte_data = []
                total_cap = 0.0
                total_int = 0.0
                
                for _, row in df_activos.iterrows():
                    int_pend, meses = calcular_interes_pendiente(row['id'], row['CAPITAL_ORIGINAL'], row['TIPO_CREDITO'], row['FECHA_OTORGAMIENTO'], get_guayaquil_time())
                    total_cap += float(row['SALDO_CAPITAL'])
                    total_int += float(int_pend)
                    reporte_data.append({
                        "SOCIO": f"{row['nombres']} {row['apellidos']}",
                        "FECHA OTORG.": row['FECHA_OTORGAMIENTO'],
                        "MESES": meses,
                        "CAPITAL VIGENTE": float(row['SALDO_CAPITAL']),
                        "INTERÉS GENERADO": round(float(int_pend), 2),
                        "TOTAL ESPERADO": round(float(row['SALDO_CAPITAL']) + float(int_pend), 2)
                    })
                
                df_rep = pd.DataFrame(reporte_data)
                st.dataframe(df_rep, use_container_width=True)
                
                col_t1, col_t2, col_t3 = st.columns(3)
                col_t1.metric("TOTAL CAPITAL VIGENTE", f"${total_cap:,.2f}")
                col_t2.metric("TOTAL INTERESES POR COBRAR", f"${total_int:,.2f}")
                col_t3.metric("GRAN TOTAL ESPERADO", f"${(total_cap + total_int):,.2f}")
                
                def crear_pdf_reporte_creditos():
                    pdf = ResumenPDF()
                    pdf.add_page()
                    pdf.set_font("Arial", 'B', 14); pdf.set_text_color(80, 80, 80)
                    pdf.cell(0, 10, clean_text("Reporte de Creditos Activos"), ln=True, align='C')
                    pdf.set_font("Arial", '', 10); pdf.cell(0, 5, f"FECHA DE CORTE: {hoy_str}", ln=True, align='C'); pdf.ln(5)
                    pdf.set_fill_color(31, 78, 120); pdf.set_text_color(255, 255, 255); pdf.set_draw_color(31, 78, 120); pdf.set_font("Arial", 'B', 9)
                    anchos = [55, 25, 20, 30, 30, 30]
                    cabs = ["SOCIO", "FECHA", "MESES", "CAPITAL", "INTERES", "TOTAL"]
                    for i, h in enumerate(cabs): pdf.cell(anchos[i], 10, h, border=1, fill=True, align='C')
                    pdf.ln()
                    pdf.set_draw_color(226, 232, 240)
                    fill = False
                    for d in reporte_data:
                        if fill: pdf.set_fill_color(244, 248, 251)
                        else: pdf.set_fill_color(255, 255, 255)
                        pdf.set_text_color(51, 51, 51); pdf.set_font("Arial", '', 8)
                        pdf.cell(anchos[0], 10, str(d['SOCIO'])[:28], border=1, fill=True)
                        pdf.cell(anchos[1], 10, str(d['FECHA OTORG.']), border=1, fill=True, align='C')
                        pdf.cell(anchos[2], 10, str(d['MESES']), border=1, fill=True, align='C')
                        pdf.cell(anchos[3], 10, f"${d['CAPITAL VIGENTE']:,.2f}", border=1, fill=True, align='R')
                        pdf.cell(anchos[4], 10, f"${d['INTERÉS GENERADO']:,.2f}", border=1, fill=True, align='R')
                        pdf.set_font("Arial", 'B', 8); pdf.cell(anchos[5], 10, f"${d['TOTAL ESPERADO']:,.2f}", border=1, fill=True, align='R')
                        pdf.ln(); fill = not fill
                    pdf.ln(5); pdf.set_fill_color(31, 78, 120); pdf.set_text_color(255, 255, 255); pdf.set_font("Arial", 'B', 10)
                    pdf.cell(100, 10, "TOTALES GENERALES:", border=0, fill=True, align='R')
                    pdf.cell(30, 10, f"${total_cap:,.2f}", border=0, fill=True, align='R')
                    pdf.cell(30, 10, f"${total_int:,.2f}", border=0, fill=True, align='R')
                    pdf.cell(30, 10, f"${(total_cap+total_int):,.2f}", border=0, fill=True, align='R')
                    try: return pdf.output(dest='S').encode('latin1')
                    except: return bytes(pdf.output())
                    
                col_dl1, col_dl2 = st.columns(2)
                with col_dl1:
                    st.download_button("📄 EXPORTAR REPORTE EN PDF", data=crear_pdf_reporte_creditos(), file_name="REPORTE_CREDITOS_VIGENTES.pdf", mime="application/pdf", use_container_width=True)
                with col_dl2:
                    if st.button("👁️ Generar y Mostrar Reporte en Imagen", type="primary", use_container_width=True):
                        st.session_state['reporte_vigentes_img'] = generar_imagen_reporte_vigentes(reporte_data, total_cap, total_int)
                
                if 'reporte_vigentes_img' in st.session_state:
                    mostrar_preview_y_botones(st.session_state['reporte_vigentes_img'], "REPORTE_CREDITOS_VIGENTES.png", "rep_vig")
            else:
                st.info("No hay créditos vigentes en este momento.")

    elif menu == "🖨️ REIMPRESIÓN":
        st.header("MÓDULO DE REIMPRESIÓN DE COMPROBANTES")
        tab_tx, tab_pagos, tab_cr = st.tabs(["DEPÓSITOS / RETIROS", "PAGOS DE CRÉDITO", "CRÉDITOS OTORGADOS"])
        
        with tab_tx:
            st.info("Busque para reimprimir vouchers de cajas en formato imagen.")
            query_tx = '''SELECT t.id, t.tipo, t.monto, t.fecha, s.nombres, s.apellidos, s.cedula FROM transacciones t JOIN socios s ON t.socio_id = s.id ORDER BY t.id DESC'''
            df_tx = get_dataframe(query_tx)
            if not df_tx.empty:
                opciones_tx = df_tx['id'].astype(str) + " - " + df_tx['nombres'] + " " + df_tx['apellidos'] + " | " + df_tx['tipo'] + " de $" + df_tx['monto'].astype(str) + " (" + df_tx['fecha'] + ")"
                tx_sel_str = st.selectbox("BUSCAR TRANSACCIÓN", opciones_tx, index=None, placeholder="✍️ Escriba el nombre del socio...")
                if tx_sel_str:
                    tx_id = int(tx_sel_str.split(" - ")[0])
                    tx_data = df_tx[df_tx['id'] == tx_id].iloc[0]
                    nombre_socio_tx = f"{tx_data['nombres']} {tx_data['apellidos']}"
                    
                    if st.button("👁️ Generar y Ver Copia del Voucher", use_container_width=True):
                        st.session_state['reimp_tx'] = generar_voucher_imagen("VOUCHER DE CAJA", f"TX-{tx_id} (COPIA)", nombre_socio_tx, tx_data['cedula'], {"MOVIMIENTO": clean_text(tx_data['tipo']), "MONTO PROCESADO": f"${tx_data['monto']:,.2f}", "FECHA ORIGINAL": tx_data['fecha'], "ESTADO": "COMPLETADO"})
                    if 'reimp_tx' in st.session_state:
                        mostrar_preview_y_botones(st.session_state['reimp_tx'], f"Copia_Voucher_TX_{tx_id}.png", "reim_tx")
            else: st.warning("No hay transacciones registradas.")

        with tab_pagos:
            st.info("Busque para reimprimir recibos de pagos de crédito en formato imagen.")
            query_pg = '''SELECT p.id as p_id, p.pago_capital, p.pago_interes, p.fecha, s.nombres, s.apellidos, s.cedula, pr.id as pr_id FROM pagos p JOIN prestamos pr ON p.prestamo_id = pr.id JOIN socios s ON pr.socio_id = s.id ORDER BY p.id DESC'''
            df_pg = get_dataframe(query_pg)
            if not df_pg.empty:
                opciones_pg = df_pg['p_id'].astype(str) + " - " + df_pg['nombres'] + " " + df_pg['apellidos'] + " | Pago Total: $" + (df_pg['pago_capital'] + df_pg['pago_interes']).astype(str) + " (" + df_pg['fecha'] + ")"
                pg_sel_str = st.selectbox("BUSCAR PAGO", opciones_pg, index=None, placeholder="✍️ Escriba el nombre del socio...")
                if pg_sel_str:
                    pg_id = int(pg_sel_str.split(" - ")[0])
                    pg_data = df_pg[df_pg['p_id'] == pg_id].iloc[0]
                    nombre_socio_pg = f"{pg_data['nombres']} {pg_data['apellidos']}"
                    if st.button("👁️ Generar y Ver Copia del Recibo", use_container_width=True):
                        saldo_actual = run_query("SELECT saldo_capital FROM prestamos WHERE id = %s", (int(pg_data['pr_id']),), returning=True)
                        total_recibido = float(pg_data['pago_capital']) + float(pg_data['pago_interes'])
                        st.session_state['reimp_pg'] = generar_voucher_imagen("VOUCHER DE PAGO", f"PG-{pg_id} (COPIA)", nombre_socio_pg, pg_data['cedula'], {
                            "CONCEPTO": "ABONO / PAGO DE CUOTA", 
                            "MONTO RECIBIDO": f"${total_recibido:,.2f}", 
                            "APLICADO A INTERÉS": f"${pg_data['pago_interes']:,.2f}", 
                            "ABONO AL CAPITAL": f"${pg_data['pago_capital']:,.2f}", 
                            "SALDO ACTUAL DEL CREDITO": f"${float(saldo_actual):,.2f}"
                        })
                    if 'reimp_pg' in st.session_state:
                        mostrar_preview_y_botones(st.session_state['reimp_pg'], f"Copia_Voucher_Pago_{pg_id}.png", "reim_pg")
            else: st.warning("No hay pagos registrados.")
            
        with tab_cr:
            st.info("Busque para reimprimir comprobantes de créditos otorgados en formato imagen.")
            query_cr = '''SELECT p.id, p.capital_original, p.tipo_credito, p.fecha_otorgamiento, s.nombres, s.apellidos, s.cedula FROM prestamos p JOIN socios s ON p.socio_id = s.id WHERE p.estado IN ('VIGENTE', 'PAGADO') ORDER BY p.id DESC'''
            df_cr = get_dataframe(query_cr)
            if not df_cr.empty:
                opciones_cr = df_cr['id'].astype(str) + " - " + df_cr['nombres'] + " " + df_cr['apellidos'] + " | Monto: $" + df_cr['capital_original'].astype(str) + " (" + df_cr['fecha_otorgamiento'] + ")"
                cr_sel_str = st.selectbox("BUSCAR CRÉDITO", opciones_cr, index=None, placeholder="✍️ Escriba el nombre del socio...")
                if cr_sel_str:
                    cr_id = int(cr_sel_str.split(" - ")[0])
                    cr_data = df_cr[df_cr['id'] == cr_id].iloc[0]
                    nombre_socio_cr = f"{cr_data['nombres']} {cr_data['apellidos']}"
                    if st.button("👁️ Generar y Ver Copia del Crédito", use_container_width=True):
                        st.session_state['reimp_cr'] = generar_voucher_imagen("CREDITO OTORGADO", f"CR-{cr_id} (COPIA)", nombre_socio_cr, cr_data['cedula'], {"MODALIDAD": clean_text(cr_data['tipo_credito']), "CAPITAL ENTREGADO": f"${cr_data['capital_original']:,.2f}", "FECHA EMISION": cr_data['fecha_otorgamiento'], "ESTADO": "REGISTRADO"})
                    if 'reimp_cr' in st.session_state:
                        mostrar_preview_y_botones(st.session_state['reimp_cr'], f"Copia_Voucher_Credito_{cr_id}.png", "reim_cr")
            else: st.warning("No hay créditos otorgados registrados.")

    elif menu == "📊 INGRESOS Y EGRESOS":
        st.header("GESTIÓN DE CAJA CHICA Y EXTRAORDINARIOS")
        with st.form("form_flujo"):
            col_fl1, col_fl2 = st.columns(2)
            with col_fl1: tipo_flujo = st.selectbox("DIRECCIÓN DEL FLUJO", ["INGRESO", "EGRESO"]); monto_flujo = st.number_input("MONTO IMPLICADO ($)", min_value=0.01, step=10.0, value=None)
            with col_fl2: categoria = st.selectbox("CLASIFICACIÓN", ["DONACION", "GASTO ADMINISTRATIVO", "MANTENIMIENTO", "OTRO"]); desc = st.text_input("CONCEPTO / DESCRIPCIÓN")
            st.write(""); 
            if st.form_submit_button("REGISTRAR ASIENTO CONTABLE"):
                if monto_flujo is None: st.error("⚠️ Ingrese un monto válido.")
                else:
                    run_query("INSERT INTO flujo_extra (tipo, categoria, monto, descripcion, fecha) VALUES (%s,%s,%s,%s,%s)", (clean_text(tipo_flujo), clean_text(categoria), float(monto_flujo), clean_text(desc), hoy_str))
                    registrar_bitacora("FLUJO EXTRA", f"{tipo_flujo} por ${monto_flujo}: {clean_text(desc)}"); st.success("REGISTRO GUARDADO EN EL LIBRO MAYOR.")

    elif menu == "⚙️ CONFIGURACIÓN":
        st.header("PANEL DE SEGURIDAD Y CONFIGURACIÓN VISUAL")
        tab_lista, tab_nuevo, tab_config = st.tabs(["CREDENCIALES ACTIVAS", "NUEVO ADMINISTRADOR", "IDENTIDAD VISUAL"])
        with tab_lista:
            df_usuarios = get_dataframe('SELECT id as "ID", username as "USUARIO", rol as "ROL" FROM usuarios')
            st.dataframe(df_usuarios, use_container_width=True)
            st.write("---"); st.write("### FORZAR RESTABLECIMIENTO DE CONTRASEÑA")
            with st.form("reset_pwd"):
                col_rp1, col_rp2 = st.columns(2)
                with col_rp1: usr_sel = st.selectbox("USUARIO OBJETIVO", df_usuarios['USUARIO'])
                with col_rp2: new_pwd = st.text_input("NUEVA CLAVE DE ACCESO", type="password"); st.write(""); btn = st.form_submit_button("EJECUTAR CAMBIO DE CLAVE")
                if btn:
                    run_query("UPDATE usuarios SET password=%s WHERE username=%s", (clean_text(new_pwd), usr_sel)); registrar_bitacora("SEGURIDAD", f"Se forzó el cambio de contraseña para el usuario {usr_sel}"); st.success("LA CONTRASEÑA HA SIDO ACTUALIZADA EN EL SISTEMA.")
        with tab_nuevo:
            with st.form("new_admin"):
                col_na1, col_na2 = st.columns(2)
                with col_na1: a_usr = st.text_input("NUEVO ALIAS (USUARIO)")
                with col_na2: a_pwd = st.text_input("CONTRASEÑA INICIAL", type="password")
                st.write(""); 
                if st.form_submit_button("CONCEDER PERMISOS DE ADMINISTRADOR"):
                    try: run_query("INSERT INTO usuarios (username, password, rol) VALUES (%s, %s, 'ADMINISTRADOR')", (clean_text(a_usr), clean_text(a_pwd))); registrar_bitacora("SEGURIDAD", f"Creado nuevo usuario Administrador: {clean_text(a_usr)}"); st.success("ADMINISTRADOR CREADO Y ACTIVO.")
                    except: st.error("EL ALIAS INDICADO YA SE ENCUENTRA EN USO.")
        
        with tab_config:
            st.write("### CONFIGURAR LOGOTIPO DEL BANCO")
            st.info("💡 **Despliegue en la Nube:** Para que la imagen del logotipo sea permanente en internet, debes añadir el archivo `logo_banco.png` directamente a tu repositorio en GitHub.")
            if os.path.exists("logo_banco.png"):
                st.image("logo_banco.png", width=150)
            else:
                st.warning("No se encontró el archivo 'logo_banco.png' en la carpeta actual del proyecto.")
                        
        st.write("<br><br>", unsafe_allow_html=True); st.error("### ⚠️ ZONA DE PELIGRO: FORMATEO DEL SISTEMA")
        with st.expander("DESPLEGAR OPCIONES DE REINICIO TOTAL"):
            confirm_text = st.text_input("Transcriba exactamente: 'BORRAR TODO'")
            if st.button("🔥 PURGAR BASE DE DATOS Y REINICIAR", type="primary"):
                if confirm_text == 'BORRAR TODO':
                    for table in ["pagos", "prestamos", "transacciones", "flujo_extra", "usuarios", "socios", "bitacora"]:
                        run_query(f"DELETE FROM {table} CASCADE")
                    run_query("INSERT INTO usuarios (username, password, rol) VALUES ('ADMIN', 'ADMIN', 'Administrador')")
                    st.success("PURGA COMPLETADA. EL SISTEMA SE REINICIARÁ AHORA."); st.session_state.clear(); st.rerun()
                else: st.error("La frase de seguridad no coincide. Operación abortada.")

    elif menu == "📖 AUDITORÍA":
        st.header("LIBRO DE AUDITORÍA DEL SISTEMA")
        df_bitacora = get_dataframe('SELECT id as "ID", fecha as "FECHA_HORA", usuario as "RESPONSABLE", accion as "EVENTO", detalle as "DESCRIPCION" FROM bitacora ORDER BY id DESC')
        st.dataframe(df_bitacora, use_container_width=True)

elif st.session_state['rol'] == 'SOCIO':
    menu = st.sidebar.radio("MI PORTAL", ["📊 MI ESTADO DE CUENTA", "🤝 MIS PRÉSTAMOS"])
    mi_id = int(st.session_state['socio_id'])
    if st.sidebar.button("CERRAR SESIÓN"): st.session_state.clear(); st.rerun()
    
    if menu == "📊 MI ESTADO DE CUENTA":
        st.header("MIS AHORROS Y MOVIMIENTOS")
        dep = run_query("SELECT SUM(monto) FROM transacciones WHERE socio_id=%s AND tipo='DEPOSITO'", (mi_id,), returning=True) or 0.0
        ret = run_query("SELECT SUM(monto) FROM transacciones WHERE socio_id=%s AND tipo='RETIRO'", (mi_id,), returning=True) or 0.0
        st.metric("LIQUIDEZ DISPONIBLE (SALDO)", f"${float(dep - ret):,.2f}")
        
        st.markdown("---")
        st.subheader("💡 Resumen de Créditos Activos")
        mis_creditos = get_dataframe("SELECT id, capital_original, tipo_credito, fecha_otorgamiento, saldo_capital FROM prestamos WHERE socio_id=%s AND estado='VIGENTE'", (mi_id,))
        
        if not mis_creditos.empty:
            num_creditos = len(mis_creditos)
            st.warning(f"**Atención:** Actualmente tienes **{num_creditos}** crédito(s) vigente(s).")
            
            for _, row in mis_creditos.iterrows():
                interes, meses = calcular_interes_pendiente(row['id'], row['capital_original'], row['tipo_credito'], row['fecha_otorgamiento'], get_guayaquil_time())
                total_pagar = float(row['saldo_capital']) + float(interes)
                
                with st.container():
                    st.markdown(f"""
                    <div style='background-color: #FFFFFF; padding: 15px; border-radius: 8px; border-left: 5px solid #EAB308; margin-bottom: 10px; box-shadow: 0px 2px 5px rgba(0,0,0,0.05);'>
                        <p style='margin:0; font-size: 14px; color: #555;'><strong>Crédito #{row['id']}</strong> - {row['tipo_credito']}</p>
                        <p style='margin:0; font-size: 14px; color: #555;'>📅 Otorgado el: {row['fecha_otorgamiento']} (Han transcurrido <strong>{meses} meses</strong>)</p>
                        <h4 style='margin:5px 0 0 0; color: #091D3E;'>Deuda actual a pagar: <strong>${total_pagar:,.2f}</strong></h4>
                        <p style='margin:0; font-size: 12px; color: #777;'>(Capital pendiente: ${float(row['saldo_capital']):,.2f} + Intereses generados a la fecha: ${float(interes):,.2f})</p>
                    </div>
                    """, unsafe_allow_html=True)
        else:
            st.success("✅ ¡Felicidades! No tienes ningún crédito pendiente de pago en este momento.")
            
        st.markdown("---")
        st.dataframe(get_dataframe('SELECT fecha as "FECHA", tipo as "TIPO", monto as "MONTO" FROM transacciones WHERE socio_id=%s ORDER BY id DESC', (mi_id,)), use_container_width=True)
        
    elif menu == "🤝 MIS PRÉSTAMOS":
        st.header("MI CARTERA DE CRÉDITOS")
        tab_lista, tab_solicitar = st.tabs(["HISTORIAL", "NUEVA SOLICITUD"])
        
        with tab_lista:
            df_mis_prestamos = get_dataframe('SELECT capital_original as "CAPITAL", saldo_capital as "PENDIENTE", tipo_credito as "TIPO", estado as "ESTADO", fecha_solicitud as "SOLICITADO", fecha_otorgamiento as "OTORGADO" FROM prestamos WHERE socio_id=%s', (mi_id,))
            if not df_mis_prestamos.empty: st.dataframe(df_mis_prestamos, use_container_width=True)
            else: st.info("Su historial de créditos está vacío.")
                
        with tab_solicitar:
            disponible, _, _, _, _ = obtener_limites_prestamo()
            st.info(f"💰 Valor disponible actual para créditos en el banco: **${disponible:,.2f}**")
            
            with st.form("form_solicitar"):
                monto_solicitado = st.number_input("MONTO REQUERIDO ($)", min_value=10.0, step=10.0, value=None)
                tipo_cred = st.selectbox("MODALIDAD DE CRÉDITO", ["NORMAL (10% MENSUAL)", "CORTO PLAZO (5 DIAS)"])
                st.write(""); 
                if st.form_submit_button("ENVIAR SOLICITUD DE CRÉDITO"):
                    if monto_solicitado is None: 
                        st.error("⚠️ Por favor, ingrese un monto válido.")
                    elif float(monto_solicitado) > disponible:
                        st.error(f"❌ El monto solicitado (${monto_solicitado:,.2f}) supera el valor disponible actual (${disponible:,.2f}).")
                    else:
                        run_query("INSERT INTO prestamos (socio_id, capital_original, saldo_capital, tipo_credito, estado, fecha_solicitud) VALUES (%s,%s,%s,%s,%s,%s)", (mi_id, float(monto_solicitado), float(monto_solicitado), clean_text(tipo_cred), 'SOLICITADO', hoy_str))
                        registrar_bitacora("NUEVA SOLICITUD", f"El socio ID {mi_id} solicitó crédito de ${monto_solicitado}")
                        st.success("LA SOLICITUD HA INGRESADO EXITOSAMENTE A LA BANDEJA DE APROBACIONES.")
