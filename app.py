import io
import json
import re
import time
import urllib.parse
import uuid
from PIL import Image
import pandas as pd
import qrcode
import requests
from supabase import Client, create_client
import streamlit as st

# --- CONFIGURAÇÃO DA PÁGINA ---
st.set_page_config(
    page_title="Karaokê Show - Palco, Votação & Ranking",
    page_icon="🎤",
    layout="wide",
    initial_sidebar_state="collapsed"
)

BUCKET_ASSETS = "karaoke-assets"


# --- CONEXÃO SUPABASE ---
@st.cache_resource
def init_supabase() -> Client:
  url = st.secrets["SUPABASE_URL"].strip().rstrip("/")
  key = st.secrets["SUPABASE_KEY"].strip()
  return create_client(url, key)


try:
  supabase = init_supabase()
except Exception:
  st.error(
      "⚠️ Configure `SUPABASE_URL` e `SUPABASE_KEY` nos Secrets do Streamlit"
      " Cloud."
  )
  st.stop()

if "device_token" not in st.session_state:
  st.session_state["device_token"] = str(uuid.uuid4())


# --- UTILITÁRIOS DE IMAGEM, STORAGE, YOUTUBE E QR CODE ---
def preparar_imagem_bytes(uploaded_file, max_width=1920):
  """Redimensiona se necessário e retorna (bytes_imagem, content_type, extensao)."""
  img = Image.open(uploaded_file)
  eh_png = uploaded_file.type == "image/png" or (
      uploaded_file.name or ""
  ).lower().endswith(".png")
  if img.width > max_width:
    ratio = max_width / float(img.width)
    nova_alt = int(float(img.height) * ratio)
    img = img.resize((max_width, nova_alt), Image.Resampling.LANCZOS)

  buf = io.BytesIO()
  if eh_png:
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), "image/png", "png"
  else:
    if img.mode in ("RGBA", "P"):
      img = img.convert("RGB")
    img.save(buf, format="JPEG", quality=88, optimize=True)
    return buf.getvalue(), "image/jpeg", "jpg"


def upload_asset_storage(uploaded_file, prefixo="asset", max_width=1920):
  """Envia logo ou moldura para o bucket karaoke-assets e retorna a URL pública."""
  if uploaded_file is None:
    return ""
  raw_bytes, mime_type, ext = preparar_imagem_bytes(
      uploaded_file, max_width=max_width
  )
  caminho = f"eventos/{prefixo}_{uuid.uuid4().hex[:10]}.{ext}"

  supabase.storage.from_(BUCKET_ASSETS).upload(
      path=caminho,
      file=raw_bytes,
      file_options={"content-type": mime_type, "upsert": "true"},
  )
  public_url = supabase.storage.from_(BUCKET_ASSETS).get_public_url(caminho)
  if isinstance(public_url, dict):
    return public_url.get("publicUrl") or public_url.get("public_url") or ""
  return str(public_url or "").strip()


def gerar_qr_code_bytes(link):
  qr = qrcode.QRCode(version=1, box_size=10, border=2)
  qr.add_data(link)
  qr.make(fit=True)
  img = qr.make_image(fill_color="black", back_color="white")
  buf = io.BytesIO()
  img.save(buf, format="PNG")
  buf.seek(0)
  return buf


def extrair_youtube_id(url):
  if not url:
    return None
  padrao = r"(?:v=|\/|youtu\.be\/|embed\/)([0-9A-Za-z_-]{11})"
  match = re.search(padrao, url)
  return match.group(1) if match else None


def _coletar_videos_yt(node, encontrados, limite=5):
  if len(encontrados) >= limite:
    return
  if isinstance(node, dict):
    vr = node.get("videoRenderer")
    if isinstance(vr, dict) and vr.get("videoId"):
      vid_id = vr["videoId"]
      runs = (vr.get("title") or {}).get("runs") or []
      titulo = runs[0].get("text") if runs else "Música Karaokê"
      duracao = ((vr.get("lengthText") or {}).get("simpleText")) or ""
      thumbs = ((vr.get("thumbnail") or {}).get("thumbnails")) or []
      thumb_url = thumbs[-1].get("url") if thumbs else ""
      encontrados.append({
          "title": titulo,
          "link": f"https://www.youtube.com/watch?v={vid_id}",
          "duration": duracao,
          "thumbnails": [{"url": thumb_url}] if thumb_url else [],
      })
      if len(encontrados) >= limite:
        return
    for v in node.values():
      _coletar_videos_yt(v, encontrados, limite=limite)
  elif isinstance(node, list):
    for item in node:
      _coletar_videos_yt(item, encontrados, limite=limite)


def buscar_videos_youtube(termo, limite=5):
  """Busca vídeos no YouTube via requests sem depender de youtube-search-python ou httpx."""
  query = urllib.parse.quote_plus(f"{termo.strip()} karaoke")
  url = f"https://www.youtube.com/results?search_query={query}&hl=pt"
  headers = {
      "User-Agent": (
          "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
          " (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
      ),
      "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
  }
  resp = requests.get(url, headers=headers, timeout=12)
  resp.raise_for_status()
  html = resp.text

  match = re.search(
      r"var ytInitialData\s*=\s*(\{.*?\});\s*</script>", html, re.DOTALL
  )
  if not match:
    match = re.search(
        r"ytInitialData\s*=\s*(\{.*?\});", html, re.DOTALL
    )
  if not match:
    return []

  dados = json.loads(match.group(1))
  resultados = []
  _coletar_videos_yt(dados, resultados, limite=limite)
  return resultados


# --- FUNÇÕES DE BANCO DE DADOS ---
def carregar_config():
  try:
    res = supabase.table("karaoke_config").select("*").eq("id", 1).execute()
    if res.data:
      return res.data[0]
  except Exception:
    pass
  return {
      "id": 1,
      "nome_evento": "CHAMPIONS LEAGUE EXPERIENCE BRASIL",
      "subtitulo": "Escaneie o QR Code, entre na fila e vote nos cantores!",
      "cor_fundo": "#07133B",
      "cor_secundaria": "#0D256E",
      "cor_destaque": "#00E5FF",
      "cor_texto": "#FFFFFF",
      "logo_url": "",
      "moldura_url": "",
      "pedidos_abertos": True,
      "votacao_aberta": True,
      "url_base_app": "",
  }


def salvar_config_db(dados):
  payload = {
      "id": 1,
      "nome_evento": dados.get("nome_evento", "KARAOKÊ SHOW"),
      "subtitulo": dados.get("subtitulo", ""),
      "cor_fundo": dados.get("cor_fundo", "#07133B"),
      "cor_secundaria": dados.get("cor_secundaria", "#0D256E"),
      "cor_destaque": dados.get("cor_destaque", "#00E5FF"),
      "cor_texto": dados.get("cor_texto", "#FFFFFF"),
      "logo_url": dados.get("logo_url", ""),
      "moldura_url": dados.get("moldura_url", ""),
      "pedidos_abertos": bool(dados.get("pedidos_abertos", True)),
      "votacao_aberta": bool(dados.get("votacao_aberta", True)),
      "url_base_app": dados.get("url_base_app", ""),
  }
  supabase.table("karaoke_config").upsert(payload).execute()


def carregar_fila():
  try:
    res = supabase.table("karaoke_fila").select("*").order("id", desc=False).execute()
    return res.data or []
  except Exception:
    return []


def adicionar_na_fila_db(cantor, musica, artista, youtube_url):
  payload = {
      "cantor": str(cantor).strip(),
      "musica": str(musica).strip(),
      "artista": str(artista).strip(),
      "youtube_url": str(youtube_url).strip(),
      "status": "aguardando",
      "nota_media": 0.0,
      "total_votos": 0,
  }
  supabase.table("karaoke_fila").insert(payload).execute()


def registrar_voto_db(apresentacao_id, device_token, nota):
  supabase.table("karaoke_votos").upsert(
      {
          "apresentacao_id": int(apresentacao_id),
          "device_token": str(device_token),
          "nota": int(nota),
      },
      on_conflict="apresentacao_id,device_token",
  ).execute()

  res_votos = (
      supabase.table("karaoke_votos")
      .select("nota")
      .eq("apresentacao_id", int(apresentacao_id))
      .execute()
  )
  lista_notas = [v["nota"] for v in (res_votos.data or [])]
  qtd = len(lista_notas)
  media = round(sum(lista_notas) / qtd, 2) if qtd > 0 else 0.0

  supabase.table("karaoke_fila").update({
      "nota_media": media,
      "total_votos": qtd,
  }).eq("id", int(apresentacao_id)).execute()
  return media, qtd


def atualizar_status_item_db(item_id, novo_status):
  supabase.table("karaoke_fila").update({"status": novo_status}).eq(
      "id", item_id
  ).execute()


def chamar_proximo_cantor_db(fila_atual):
  for item in fila_atual:
    if item["status"] == "cantando":
      atualizar_status_item_db(item["id"], "concluido")
  aguardando = [i for i in fila_atual if i["status"] == "aguardando"]
  if aguardando:
    atualizar_status_item_db(aguardando[0]["id"], "cantando")
    return aguardando[0]
  return None


def limpar_evento_db():
  supabase.table("karaoke_votos").delete().neq("id", 0).execute()
  supabase.table("karaoke_fila").delete().neq("id", 0).execute()


def obter_top_5_ranking(fila_atual):
  avaliados = [
      i
      for i in fila_atual
      if i["status"] in ("concluido", "cantando")
      and (i.get("total_votos") or 0) > 0
  ]
  avaliados.sort(
      key=lambda x: (
          float(x.get("nota_media") or 0.0),
          int(x.get("total_votos") or 0),
      ),
      reverse=True,
  )
  return avaliados[:5]


# --- CARREGAR DADOS E ROTA ---
cfg = carregar_config()
fila = carregar_fila()

query_params = st.query_params
tela_ativa = query_params.get("tela", "admin").lower()
chroma_mode = query_params.get("chroma", "0") == "1"

cor_fundo = (
    "#00FF00"
    if (tela_ativa == "projecao" and chroma_mode)
    else (cfg.get("cor_fundo") or "#07133B")
)
cor_sec = cfg.get("cor_secundaria") or "#0D256E"
cor_dest = cfg.get("cor_destaque") or "#00E5FF"
cor_txt = cfg.get("cor_texto") or "#FFFFFF"
moldura_src = (cfg.get("moldura_url") or "").strip()

bg_css = f"background-color: {cor_fundo};"
if moldura_src and tela_ativa in ("projecao", "letra") and not chroma_mode:
  bg_css = f"""
        background-color: {cor_fundo};
        background-image: url("{moldura_src}");
        background-size: 100% 100%;
        background-repeat: no-repeat;
        background-position: center center;
    """

st.markdown(
    f"""
    <style>
    .stApp {{
        {bg_css}
        color: {cor_txt};
    }}
    .card-karaoke {{
        background-color: {cor_sec};
        border: 2px solid {cor_dest};
        border-radius: 14px;
        padding: 16px;
        margin-bottom: 12px;
        box-shadow: 0 4px 16px rgba(0,0,0,0.45);
    }}
    .badge-palco {{
        background-color: {cor_dest};
        color: #000000;
        font-weight: 900;
        padding: 4px 12px;
        border-radius: 20px;
        font-size: 13px;
        display: inline-block;
        margin-bottom: 6px;
    }}
    input, textarea, select {{
        background-color: {cor_sec} !important;
        color: {cor_txt} !important;
        border: 1px solid {cor_dest} !important;
        border-radius: 8px !important;
    }}
    .stButton>button {{
        background-color: {cor_dest} !important;
        color: #000000 !important;
        font-weight: 900 !important;
        border-radius: 10px !important;
        border: none !important;
        padding: 0.65rem 1.2rem !important;
    }}
    h1, h2, h3 {{
        color: {cor_dest} !important;
    }}
    p, label, span, div {{
        color: {cor_txt};
    }}
    </style>
""",
    unsafe_allow_html=True,
)

# ==============================================================================
# TELA 4: CELULAR DO CONVIDADO (?tela=cliente) — VOTAÇÃO + BUSCA YT + RANKING
# ==============================================================================
if tela_ativa == "cliente":
  if cfg.get("logo_url"):
    col_l1, col_l2, col_l3 = st.columns([1, 1.2, 1])
    with col_l2:
      st.image(cfg["logo_url"], use_container_width=True)

  st.markdown(
      f"<h1 style='text-align:center; margin-bottom:0; font-size:24px;'>🎤"
      f" {cfg['nome_evento']}</h1>",
      unsafe_allow_html=True,
  )
  st.markdown(
      f"<p style='text-align:center; opacity:0.85;"
      f" font-size:14px;'>{cfg['subtitulo']}</p>",
      unsafe_allow_html=True,
  )

  cantando = [i for i in fila if i["status"] == "cantando"]
  aguardando = [i for i in fila if i["status"] == "aguardando"]
  top5 = obter_top_5_ranking(fila)

  if cantando:
    atual = cantando[0]
    nota_at = float(atual.get("nota_media") or 0.0)
    votos_at = int(atual.get("total_votos") or 0)

    st.markdown(
        f"""
        <div class="card-karaoke" style="text-align:center;">
            <span class="badge-palco">🔥 NO PALCO AGORA — DÊ SUA NOTA!</span>
            <h2 style="margin:4px 0;">{atual['cantor']}</h2>
            <p style="margin:0; font-size:15px;">🎵 {atual['musica']}</p>
            <p style="margin-top:8px; font-size:18px; font-weight:bold;">⭐ Média Atual: {nota_at:.2f} / 5.0 ({votos_at} votos)</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if cfg.get("votacao_aberta", True):
      st.markdown(
          "<p style='text-align:center; font-weight:bold;'>Toque na nota para"
          " votar nesta apresentação:</p>",
          unsafe_allow_html=True,
      )
      v_cols = st.columns(5)
      for n in range(1, 6):
        with v_cols[n - 1]:
          if st.button(
              f"{n} ⭐", key=f"voto_{atual['id']}_{n}", use_container_width=True
          ):
            nova_m, novo_q = registrar_voto_db(
                atual["id"], st.session_state["device_token"], n
            )
            st.success(f"Voto {n}⭐ computado! Média: {nova_m:.2f}")
            time.sleep(0.8)
            st.rerun()

  tab_c_pedir, tab_c_fila, tab_c_rank = st.tabs(
      ["🎶 Cantar", f"📋 Fila ({len(aguardando)})", "🏆 Top 5"]
  )

  with tab_c_pedir:
    if not cfg.get("pedidos_abertos", True):
      st.warning("⏸️ Os pedidos de novas músicas estão pausados no momento.")
    else:
      c_nome = st.text_input(
          "1. Seu Nome ou Nome da Dupla *",
          placeholder="Ex: Carlos & Ana",
          key="cli_nome_inp",
      )
      col_b1, col_b2 = st.columns([3, 1])
      with col_b1:
        termo_busca = st.text_input(
            "2. Digite a música ou cantor *",
            placeholder="Ex: Evidências Chitãozinho",
            key="cli_busca_yt",
        )
      with col_b2:
        st.markdown("<br>", unsafe_allow_html=True)
        btn_buscar_yt = st.button("🔎 Buscar", use_container_width=True)

      if btn_buscar_yt and termo_busca.strip():
        with st.spinner("Buscando versões karaokê no YouTube..."):
          try:
            st.session_state["resultados_yt"] = buscar_videos_youtube(
                termo_busca.strip(), limite=5
            )
          except Exception as e:
            st.error(f"Não foi possível buscar agora: {e}")

      resultados = st.session_state.get("resultados_yt", [])
      if resultados:
        st.markdown("**3. Toque na versão que deseja cantar:**")
        for idx_v, vid in enumerate(resultados):
          v_titulo = vid.get("title", "Música Karaokê")
          v_link = vid.get("link", "")
          v_duracao = vid.get("duration", "")
          v_thumbs = vid.get("thumbnails", [])
          v_thumb_url = v_thumbs[0]["url"] if v_thumbs else ""

          with st.container():
            vc1, vc2 = st.columns([1.2, 2.5])
            with vc1:
              if v_thumb_url:
                st.image(v_thumb_url, use_container_width=True)
            with vc2:
              st.markdown(f"**{v_titulo}**")
              st.caption(f"⏱️ Duração: {v_duracao}")
              if st.button(
                  "✅ ESCOLHER ESTA MÚSICA",
                  key=f"sel_vid_{idx_v}",
                  use_container_width=True,
              ):
                if not c_nome.strip():
                  st.error(
                      "⚠️ Digite seu nome ou nome da dupla lá em cima antes de"
                      " escolher!"
                  )
                else:
                  adicionar_na_fila_db(c_nome.strip(), v_titulo, "", v_link)
                  st.session_state["resultados_yt"] = []
                  st.success(
                      f"🎤 Show, **{c_nome}**! Música adicionada na posição"
                      f" **#{len(aguardando) + 1}**!"
                  )
                  time.sleep(1.2)
                  st.rerun()
          st.markdown("---")

  with tab_c_fila:
    if not aguardando:
      st.info("A fila está livre! Cadastre sua música na aba 'Cantar'.")
    else:
      for idx, item in enumerate(aguardando, start=1):
        st.markdown(
            f"""
                <div class="card-karaoke" style="padding:10px 14px;">
                    <b>#{idx} • {item['cantor']}</b><br/>
                    <span style="opacity:0.85;">🎵 {item['musica']}</span>
                </div>
                """,
            unsafe_allow_html=True,
        )

  with tab_c_rank:
    if not top5:
      st.info("Ainda não há apresentações votadas no ranking.")
    else:
      medalhas = ["🥇", "🥈", "🥉", "4º", "5º"]
      for idx, r in enumerate(top5):
        st.markdown(
            f"""
                <div class="card-karaoke" style="padding:12px 16px;">
                    <b style="font-size:18px;">{medalhas[idx]} {r['cantor']} — ⭐ {float(r['nota_media']):.2f}</b><br/>
                    <span style="opacity:0.85;">🎵 {r['musica']} ({r['total_votos']} votos)</span>
                </div>
                """,
            unsafe_allow_html=True,
        )

  if st.button("🔄 Atualizar Tela", use_container_width=True):
    st.rerun()

# ==============================================================================
# TELA 2: TV DE RETORNO DO CANTOR (?tela=letra) — LETRA EM TELA CHEIA
# ==============================================================================
elif tela_ativa == "letra":
  cantando = [i for i in fila if i["status"] == "cantando"]
  aguardando = [i for i in fila if i["status"] == "aguardando"]

  if cantando:
    atual = cantando[0]
    prox_txt = (
        f" | ⏭️ Próximo: {aguardando[0]['cantor']}" if aguardando else ""
    )
    st.markdown(
        f"""
        <div class="card-karaoke" style="padding:10px 18px; display:flex; justify-content:space-between; align-items:center;">
            <div>
                <span class="badge-palco">🎤 NO PALCO</span>
                <span style="font-size:24px; font-weight:900; margin-left:10px;">{atual['cantor']}</span>
                <span style="font-size:18px; opacity:0.9; margin-left:10px;">— 🎵 {atual['musica']}</span>
            </div>
            <div style="font-size:15px; font-weight:bold;">{prox_txt}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    yt_id = extrair_youtube_id(atual.get("youtube_url", ""))
    if yt_id:
      st.markdown(
          f"""
            <iframe width="100%" height="620"
                src="https://www.youtube.com/embed/{yt_id}?autoplay=1&rel=0"
                frameborder="0" allow="autoplay; encrypted-media" allowfullscreen
                style="border-radius:12px; border: 2px solid {cor_dest};">
            </iframe>
            """,
          unsafe_allow_html=True,
      )
    else:
      st.markdown(
          f"""
            <div class="card-karaoke" style="text-align:center; padding:120px 20px;">
                <h1 style="font-size:56px;">🎤 {atual['cantor']}</h1>
                <h2>🎵 {atual['musica']}</h2>
                <p style="font-size:20px; opacity:0.8;">Aguardando operador carregar o vídeo da letra...</p>
            </div>
            """,
          unsafe_allow_html=True,
      )
      time.sleep(5)
      st.rerun()
  else:
    st.markdown(
        f"""
        <div class="card-karaoke" style="text-align:center; padding:140px 20px;">
            <h1 style="font-size:58px;">🎤 {cfg['nome_evento']}</h1>
            <h2 style="opacity:0.9;">{cfg['subtitulo']}</h2>
            <p style="font-size:22px; margin-top:24px;">Aguardando próximo cantor subir ao palco...</p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    time.sleep(6)
    st.rerun()

# ==============================================================================
# TELA 3: PROJEÇÃO / OBS STUDIO (?tela=projecao) — QR CODE + NOTA AO VIVO + TOP 5
# ==============================================================================
elif tela_ativa == "projecao":
  cantando = [i for i in fila if i["status"] == "cantando"]
  aguardando = [i for i in fila if i["status"] == "aguardando"]
  top5 = obter_top_5_ranking(fila)
  url_base = (cfg.get("url_base_app") or "").strip().rstrip("/")
  link_cliente = f"{url_base}/?tela=cliente" if url_base else ""

  col_p_esq, col_p_centro, col_p_dir = st.columns([1.05, 2.1, 1.05])

  with col_p_esq:
    if cfg.get("logo_url"):
      st.image(cfg["logo_url"], use_container_width=True)
    if link_cliente:
      qr_bytes = gerar_qr_code_bytes(link_cliente)
      st.image(
          qr_bytes,
          caption="📱 ESCANEIE PARA CANTAR E VOTAR",
          use_container_width=True,
      )

  with col_p_centro:
    if cantando:
      atual = cantando[0]
      nota_at = float(atual.get("nota_media") or 0.0)
      votos_at = int(atual.get("total_votos") or 0)
      st.markdown(
          f"""
            <div class="card-karaoke" style="text-align:center; padding:22px;">
                <span class="badge-palco" style="font-size:16px;">🔴 AO VIVO NO PALCO</span>
                <h1 style="font-size:44px; margin:8px 0;">{atual['cantor']}</h1>
                <h3 style="margin:4px 0;">🎵 {atual['musica']}</h3>
                <div style="margin-top:16px; padding:12px; border-radius:12px; background:rgba(0,0,0,0.45);">
                    <span style="font-size:34px; font-weight:900;">⭐ {nota_at:.2f} / 5.0</span><br/>
                    <span style="font-size:15px; opacity:0.85;">({votos_at} votos do público — Vote pelo QR Code!)</span>
                </div>
            </div>
            """,
          unsafe_allow_html=True,
      )
    else:
      st.markdown(
          f"""
            <div class="card-karaoke" style="text-align:center; padding:40px 20px;">
                <h1 style="font-size:46px;">🎤 {cfg['nome_evento']}</h1>
                <p style="font-size:20px;">{cfg['subtitulo']}</p>
            </div>
            """,
          unsafe_allow_html=True,
      )

    if aguardando:
      st.markdown(
          f"""
            <div class="card-karaoke" style="padding:12px 18px; text-align:center;">
                <span class="badge-palco">🔔 PREPARE-SE (PRÓXIMO DA FILA)</span>
                <h3 style="margin:4px 0;">{aguardando[0]['cantor']} — 🎵 {aguardando[0]['musica']}</h3>
            </div>
            """,
          unsafe_allow_html=True,
      )

  with col_p_dir:
    st.markdown(
        f"""
        <div class="card-karaoke" style="padding:14px;">
            <h3 style="text-align:center; margin-top:0;">🏆 TOP 5 DO EVENTO</h3>
        """,
        unsafe_allow_html=True,
    )
    if not top5:
      st.markdown(
          "<p style='text-align:center; opacity:0.8;'>Aguardando primeiras"
          " notas...</p></div>",
          unsafe_allow_html=True,
      )
    else:
      medalhas = ["🥇", "🥈", "🥉", "4º", "5º"]
      html_rank = ""
      for idx, r in enumerate(top5):
        html_rank += f"""
                <div style="padding:8px 0; border-bottom:1px solid rgba(255,255,255,0.15);">
                    <b style="font-size:17px;">{medalhas[idx]} {r['cantor']}</b><br/>
                    <span style="font-size:14px;">⭐ <b>{float(r['nota_media']):.2f}</b> ({r['total_votos']} votos)</span>
                </div>
                """
      st.markdown(html_rank + "</div>", unsafe_allow_html=True)

  time.sleep(5)
  st.rerun()

# ==============================================================================
# TELA 1: PAINEL DO OPERADOR / ADMIN (NOTEBOOK)
# ==============================================================================
else:
  col_hdr1, col_hdr2 = st.columns([3, 1])
  with col_hdr1:
    st.title(f"🎛️ Painel Admin Karaokê — {cfg['nome_evento']}")
  with col_hdr2:
    if st.button("🔄 Atualizar Painel", use_container_width=True):
      st.rerun()

  tab_palco, tab_rank, tab_visual, tab_telas = st.tabs([
      "🎤 Controle de Palco & Fila",
      "🏆 Ranking Top 5 & Votos",
      "🎨 Identidade Visual & Moldura",
      "📺 Links das 4 Telas & QR Code",
  ])

  with tab_palco:
    cantando = [i for i in fila if i["status"] == "cantando"]
    aguardando = [i for i in fila if i["status"] == "aguardando"]

    b1, b2, b3, b4 = st.columns(4)
    with b1:
      if st.button("⏭️ CHAMAR PRÓXIMO", use_container_width=True):
        prox = chamar_proximo_cantor_db(fila)
        if prox:
          st.success(f"No palco: {prox['cantor']}")
        else:
          st.info("Fila encerrada.")
        time.sleep(0.6)
        st.rerun()
    with b2:
      if cantando and st.button("⏹️ Finalizar Atual", use_container_width=True):
        atualizar_status_item_db(cantando[0]["id"], "concluido")
        st.rerun()
    with b3:
      ped_ab = cfg.get("pedidos_abertos", True)
      if st.button(
          "⏸️ Pausar Fila QR" if ped_ab else "▶️ Abrir Fila QR",
          use_container_width=True,
      ):
        salvar_config_db({**cfg, "pedidos_abertos": not ped_ab})
        st.rerun()
    with b4:
      vot_ab = cfg.get("votacao_aberta", True)
      if st.button(
          "🔒 Travar Votos" if vot_ab else "🔓 Liberar Votos",
          use_container_width=True,
      ):
        salvar_config_db({**cfg, "votacao_aberta": not vot_ab})
        st.rerun()

    st.markdown("---")

    if cantando:
      atual = cantando[0]
      st.markdown(
          f"""
            <div class="card-karaoke">
                <span class="badge-palco">🔴 NO PALCO AGORA</span>
                <h2 style="margin:4px 0;">{atual['cantor']} — 🎵 {atual['musica']}</h2>
                <p style="margin:0;">⭐ Nota ao vivo: <b>{float(atual.get('nota_media') or 0.0):.2f}</b> ({atual.get('total_votos') or 0} votos)</p>
            </div>
            """,
          unsafe_allow_html=True,
      )

      lk1, lk2 = st.columns([3, 1])
      with lk1:
        novo_yt = st.text_input(
            "Link do YouTube Karaokê para a TV de Retorno:",
            value=atual.get("youtube_url", ""),
            key=f"yt_{atual['id']}",
        )
      with lk2:
        st.markdown("<br>", unsafe_allow_html=True)
        if st.button("📺 Enviar Vídeo p/ TV", use_container_width=True):
          supabase.table("karaoke_fila").update(
              {"youtube_url": novo_yt.strip()}
          ).eq("id", atual["id"]).execute()
          st.success("Vídeo enviado para a Tela 2 (TV de Retorno)!")
          st.rerun()

      q_yt = urllib.parse.quote(f"{atual['musica']} karaoke")
      st.markdown(
          f"🔎 [Buscar '{atual['musica']} karaoke' no YouTube para copiar o"
          f" link](https://www.youtube.com/results?search_query={q_yt})"
      )

    st.markdown(f"### 📋 Fila de Espera ({len(aguardando)})")
    if not aguardando:
      st.info("Ninguém na fila de espera.")
    else:
      for idx, item in enumerate(aguardando, start=1):
        c1, c2, c3, c4 = st.columns([3, 2, 1, 1])
        with c1:
          st.markdown(f"**#{idx} — {item['cantor']}** | 🎵 *{item['musica']}*")
        with c2:
          q_it = urllib.parse.quote(f"{item['musica']} karaoke")
          st_yt = "✅ Link OK" if item.get("youtube_url") else "⚠️ Sem link"
          st.markdown(
              f"{st_yt} •"
              f" [Buscar YT](https://www.youtube.com/results?search_query={q_it})"
          )
        with c3:
          if st.button("🎤 Subir", key=f"up_{item['id']}"):
            for c_at in cantando:
              atualizar_status_item_db(c_at["id"], "concluido")
            atualizar_status_item_db(item["id"], "cantando")
            st.rerun()
        with c4:
          if st.button("❌ Pular", key=f"skip_{item['id']}"):
            atualizar_status_item_db(item["id"], "pulado")
            st.rerun()

    st.markdown("---")
    with st.expander("➕ Inserir Cantor Manualmente"):
      with st.form("form_manual_admin", clear_on_submit=True):
        m1, m2, m3, m4 = st.columns(4)
        with m1:
          mc = st.text_input("Cantor / Dupla")
        with m2:
          mm = st.text_input("Música")
        with m3:
          ma = st.text_input("Artista")
        with m4:
          mu = st.text_input("Link YouTube")
        if st.form_submit_button("➕ Adicionar à Fila", use_container_width=True):
          if mc and mm:
            adicionar_na_fila_db(mc, mm, ma, mu)
            st.rerun()

  with tab_rank:
    st.subheader("🏆 Classificação Geral & Top 5 para Premiação")
    top5 = obter_top_5_ranking(fila)
    if not top5:
      st.info("Nenhuma apresentação avaliada ainda.")
    else:
      df_r = pd.DataFrame(top5)[
          ["cantor", "musica", "nota_media", "total_votos"]
      ]
      df_r.index = [
          "🥇 1º Lugar",
          "🥈 2º Lugar",
          "🥉 3º Lugar",
          "4º Lugar",
          "5º Lugar",
      ][: len(df_r)]
      st.dataframe(
          df_r.rename(
              columns={
                  "cantor": "Cantor / Dupla",
                  "musica": "Música",
                  "nota_media": "Média (1 a 5)",
                  "total_votos": "Total de Votos",
              }
          ),
          use_container_width=True,
      )

    with st.expander("🗑️ Zerar Fila e Votos (Iniciar Novo Evento)"):
      if st.button("Limpar Tudo Agora", key="btn_zerar_tudo"):
        limpar_evento_db()
        st.warning("Fila e votos zerados para o novo evento!")
        st.rerun()

  with tab_visual:
    st.subheader("🎨 Personalização Multi-Eventos (Supabase Storage)")
    st.markdown(
        "Envie a **Logo** e a **Moldura 16:9** do evento para o bucket"
        " `karaoke-assets` e salve as cores."
    )

    with st.form("form_id_visual"):
      v1, v2 = st.columns(2)
      with v1:
        v_nome = st.text_input(
            "Nome do Evento",
            value=cfg.get("nome_evento", "CHAMPIONS LEAGUE EXPERIENCE BRASIL"),
        )
        v_sub = st.text_input("Frase de Chamada", value=cfg.get("subtitulo", ""))
        v_url = st.text_input(
            "URL Base deste App no Streamlit Cloud",
            value=cfg.get("url_base_app", ""),
            placeholder="https://seu-karaoke.streamlit.app",
        )

        st.markdown("#### 🖼️ Upload para Supabase Storage (`karaoke-assets`)")
        up_logo = st.file_uploader(
            "Enviar Nova Logo (PNG/JPG)",
            type=["png", "jpg", "jpeg"],
            key="up_logo_ev",
        )
        up_moldura = st.file_uploader(
            "Enviar Nova Moldura 16:9 (PNG/JPG)",
            type=["png", "jpg", "jpeg"],
            key="up_mold_ev",
        )

        col_rm1, col_rm2 = st.columns(2)
        with col_rm1:
          remover_logo = st.checkbox("Remover Logo atual")
        with col_rm2:
          remover_moldura = st.checkbox("Remover Moldura atual")

      with v2:
        st.markdown("#### 🎨 Paleta de Cores")
        cp1, cp2 = st.columns(2)
        with cp1:
          c_bg = st.color_picker(
              "Fundo Principal", value=cfg.get("cor_fundo", "#07133B")
          )
          c_dt = st.color_picker(
              "Destaque / Botões", value=cfg.get("cor_destaque", "#00E5FF")
          )
        with cp2:
          c_sc = st.color_picker(
              "Cards / Caixas", value=cfg.get("cor_secundaria", "#0D256E")
          )
          c_tx = st.color_picker(
              "Textos", value=cfg.get("cor_texto", "#FFFFFF")
          )

        if cfg.get("logo_url"):
          st.image(cfg["logo_url"], caption="Logo Atual no Storage", width=150)
        if cfg.get("moldura_url"):
          st.image(
              cfg["moldura_url"],
              caption="Moldura 16:9 Atual no Storage",
              width=260,
          )

      if st.form_submit_button(
          "💾 Aplicar Identidade Visual do Evento", use_container_width=True
      ):
        try:
          logo_final = (
              ""
              if remover_logo
              else (
                  upload_asset_storage(up_logo, prefixo="logo", max_width=800)
                  if up_logo
                  else cfg.get("logo_url", "")
              )
          )
          moldura_final = (
              ""
              if remover_moldura
              else (
                  upload_asset_storage(
                      up_moldura, prefixo="moldura", max_width=1920
                  )
                  if up_moldura
                  else cfg.get("moldura_url", "")
              )
          )

          salvar_config_db({
              "nome_evento": v_nome.strip(),
              "subtitulo": v_sub.strip(),
              "logo_url": logo_final,
              "moldura_url": moldura_final,
              "url_base_app": v_url.strip().rstrip("/"),
              "cor_fundo": c_bg,
              "cor_secundaria": c_sc,
              "cor_destaque": c_dt,
              "cor_texto": c_tx,
              "pedidos_abertos": cfg.get("pedidos_abertos", True),
              "votacao_aberta": cfg.get("votacao_aberta", True),
          })
          st.success(
              "✅ Identidade visual salva e enviada para o Supabase Storage!"
          )
          time.sleep(0.8)
          st.rerun()
        except Exception as e:
          st.error(f"❌ Falha ao salvar/enviar para o Storage: {e}")

  with tab_telas:
    st.subheader("📺 Distribuição das Telas & QR Code")
    url_app = (cfg.get("url_base_app") or "").strip().rstrip("/")
    if not url_app:
      st.warning(
          "⚠️ Informe a **URL Base deste App** na aba **🎨 Identidade Visual &"
          " Moldura** para gerar os links e o QR Code."
      )
    else:
      q1, q2 = st.columns([1, 2.2])
      with q1:
        qr_png = gerar_qr_code_bytes(f"{url_app}/?tela=cliente")
        st.image(
            qr_png,
            caption="QR Code (Fila + Votação)",
            use_container_width=True,
        )
        st.download_button(
            "📥 Baixar QR Code PNG",
            data=qr_png,
            file_name="QRCode_Karaoke.png",
            mime="image/png",
            use_container_width=True,
        )
      with q2:
        st.text_input(
            "📱 Tela 4 — Celular dos Convidados (QR Code):",
            value=f"{url_app}/?tela=cliente",
        )
        st.text_input(
            "📺 Tela 2 — TV de Retorno da Letra (F11):",
            value=f"{url_app}/?tela=letra",
        )
        st.text_input(
            "🎥 Tela 3 — Projeção / OBS (Com Moldura do Evento):",
            value=f"{url_app}/?tela=projecao",
        )
        st.text_input(
            "🟩 Tela 3 — Projeção / OBS (Fundo Verde Chroma Key):",
            value=f"{url_app}/?tela=projecao&chroma=1",
        )
