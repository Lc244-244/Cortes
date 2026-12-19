"""Cortes de lives 100% gratuito: Gemini (plano grátis) + legendas automáticas do YouTube + GitHub Actions.
Agentes: Curador -> Editor-chefe -> Redator -> Revisor -> Publicador."""
import os, re, sys, json, time, shlex, subprocess, traceback, datetime as dt
from google import genai
from google.genai import types

UTC = dt.timezone.utc
PASTA, ESTADO = "saida", "estado.json"
SHORTS = int(os.getenv("SHORTS_POR_LIVE", 5))
LONGOS = int(os.getenv("LONGOS_POR_LIVE", 1))
MODELO = os.getenv("GEMINI_MODEL", "gemini-flash-latest")  # confira um modelo grátis em aistudio.google.com
YT = ["yt-dlp"] + shlex.split(os.getenv("YTDLP_EXTRA", ""))
_cli = None

# ---------- Agentes ----------
class Agente:
    def __init__(self, nome, sistema):
        self.nome, self.sistema = nome, sistema + "\nResponda SOMENTE com JSON válido."

    def __call__(self, prompt):
        global _cli
        _cli = _cli or genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip())
        for t in range(6):
            try:
                r = _cli.models.generate_content(model=MODELO, contents=prompt,
                    config=types.GenerateContentConfig(system_instruction=self.sistema,
                                                       response_mime_type="application/json"))
                dado = json.loads(re.sub(r"^```(?:json)?|```$", "", r.text.strip(), flags=re.M).strip())
                time.sleep(5)  # respeita o limite por minuto do plano grátis
                return dado
            except json.JSONDecodeError:
                prompt += "\n\n(Responda apenas JSON válido.)"
            except Exception as e:
                print(f"[{self.nome}] erro: {e} | aguardando")
                time.sleep(20 * (t + 1))
        raise RuntimeError(f"Agente {self.nome} falhou")

curador = Agente("Curador", "Você caça os melhores momentos de lives: engraçados, polêmicos, emocionantes ou "
    "informativos, compreensíveis fora do contexto. Shorts: 20-60s. Longos: 3-10min. "
    'Formato: [{"inicio":seg,"fim":seg,"tipo":"short|longo","motivo":""}]')
editor = Agente("Editor-chefe", "Você é editor-chefe de um canal de cortes. Remove sobreposições e escolhe o "
    "melhor conjunto, variando assuntos. Devolva a lista no mesmo formato da entrada.")
redator = Agente("Redator", "Escreva título (máx 70 caracteres, atraente e fiel ao conteúdo, sem enganar), "
    'descrição curta e tags para YouTube em português. Formato: {"titulo":"","descricao":"","tags":[]}')
revisor = Agente("Revisor", "Revise cortes antes de publicar no YouTube. Reprove se houver: discurso de ódio, "
    "assédio, dados pessoais, sexual explícito, violência gráfica, desinformação perigosa, título enganoso "
    "ou corte que distorce a fala. Em dúvida real, reprove. "
    'Formato: {"aprovado":true,"motivo":"","titulo_corrigido":null}')

# ---------- Ferramentas ----------
def listar_lives(canal, n=5):
    canal = canal.strip().rstrip("/")
    r = subprocess.run(YT + ["--flat-playlist", "-J", "--playlist-end", str(n), canal + "/streams"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print("ERRO do yt-dlp ao listar as lives:")
        print(r.stderr[-2000:])
        raise SystemExit(1)
    lives = [e for e in json.loads(r.stdout).get("entries", [])
             if e.get("live_status") not in ("is_live", "is_upcoming")]
    print(f"lives encontradas: {len(lives)}")
    return lives

def legendas(vid, pasta):
    os.makedirs(pasta, exist_ok=True)
    subprocess.run(YT + ["--skip-download", "--write-auto-subs", "--sub-langs", "pt.*,pt", "--sub-format", "vtt",
                         "-o", f"{pasta}/leg", f"https://www.youtube.com/watch?v={vid}"])
    arqs = [a for a in os.listdir(pasta) if a.endswith(".vtt")]
    if not arqs:
        return []
    ts = re.compile(r"(\d+):(\d+):(\d+\.\d+) --> (\d+):(\d+):(\d+\.\d+)")
    segs, cur, ultimo = [], None, ""
    for linha in open(f"{pasta}/{arqs[0]}", encoding="utf-8"):
        m = ts.search(linha)
        if m:
            g = m.groups()
            cur = (int(g[0]) * 3600 + int(g[1]) * 60 + float(g[2]),
                   int(g[3]) * 3600 + int(g[4]) * 60 + float(g[5]))
        elif cur and linha.strip() and not linha.startswith(("WEBVTT", "Kind:", "Language:")):
            t = re.sub(r"<[^>]+>", "", linha).strip()
            if t and t != ultimo:
                segs.append((cur[0], cur[1], t))
                ultimo = t
    return segs

def blocos(segs, minutos=15):
    atual, ini = [], segs[0][0]
    for s in segs:
        if s[0] - ini > minutos * 60 and atual:
            yield atual
            atual, ini = [], s[0]
        atual.append(s)
    if atual:
        yield atual

def texto(segs, ini=None, fim=None):
    return "\n".join(f"[{s:.0f}-{e:.0f}] {t}" for s, e, t in segs
                     if (ini is None or e > ini) and (fim is None or s < fim))

def ajustar(c, segs):
    c["inicio"] = min((s[0] for s in segs), key=lambda x: abs(x - float(c["inicio"])))
    c["fim"] = min((s[1] for s in segs), key=lambda x: abs(x - float(c["fim"])))
    return c

def cortar(vid, c, destino):
    tmp = destino + ".tmp.mp4"
    subprocess.run(YT + ["-f", "bv*[height<=1080]+ba/b", "--merge-output-format", "mp4",
        "--download-sections", f"*{c['inicio']:.0f}-{c['fim']:.0f}", "--force-keyframes-at-cuts",
        "-o", tmp, f"https://www.youtube.com/watch?v={vid}"], check=True)
    vf = "crop=ih*9/16:ih,scale=1080:1920" if c["tipo"] == "short" else "scale=1920:1080"
    subprocess.run(["ffmpeg", "-y", "-i", tmp, "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
                    "-c:a", "aac", destino], check=True)
    os.remove(tmp)

def proximo_slot(ultimo):
    horas = sorted(int(h) for h in os.getenv("HORAS_UTC", "12,17").split(","))
    base = dt.datetime.now(UTC) + dt.timedelta(hours=1)
    if ultimo:
        base = max(base, dt.datetime.fromisoformat(ultimo))
    d = base.date()
    while True:
        for h in horas:
            s = dt.datetime(d.year, d.month, d.day, h, tzinfo=UTC)
            if s > base:
                return s
        d += dt.timedelta(days=1)

def enviar(arq, titulo, desc, tags, quando):
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    cred = Credentials(None, refresh_token=os.environ["GOOGLE_REFRESH_TOKEN"].strip(),
        token_uri="https://oauth2.googleapis.com/token", client_id=os.environ["GOOGLE_CLIENT_ID"].strip(),
        client_secret=os.environ["GOOGLE_CLIENT_SECRET"].strip(),
        scopes=["https://www.googleapis.com/auth/youtube.upload"])
    cred.refresh(Request())
    corpo = {"snippet": {"title": titulo[:100], "description": desc, "tags": tags, "categoryId": "24"},
             "status": {"privacyStatus": "private", "publishAt": quando.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "selfDeclaredMadeForKids": False}}
    build("youtube", "v3", credentials=cred).videos().insert(part="snippet,status", body=corpo,
        media_body=MediaFileUpload(arq, resumable=True)).execute()

# ---------- Orquestrador ----------
def carregar():
    if os.path.exists(ESTADO):
        return json.load(open(ESTADO))
    return {"processadas": [], "tentativas": {}, "ultimo_slot": None, "log": []}

def salvar(st):
    json.dump(st, open(ESTADO, "w"), ensure_ascii=False, indent=2)

def processar_live(vid, st):
    pasta = f"{PASTA}/{vid}"
    segs = legendas(vid, pasta)
    if not segs:
        print("legenda automática ainda indisponível")
        return False
    cands = []
    for b in blocos(segs):
        try:
            cands += curador(f"Transcrição:\n{texto(b)}")
        except Exception as e:
            print("curador falhou:", e)
    escolhidos = editor(f"Candidatos:\n{json.dumps(cands, ensure_ascii=False)}\n\n"
                        f"Escolha os {SHORTS} melhores shorts e {LONGOS} melhor(es) longo(s).")
    for i, c in enumerate(escolhidos, 1):
        try:
            c = ajustar(c, segs)
            if c["fim"] - c["inicio"] < 5:
                continue
            trecho = texto(segs, c["inicio"], c["fim"])
            copy = redator(f"Tipo: {c['tipo']}\nTrecho:\n{trecho}")
            v = revisor(f"Título: {copy['titulo']}\nDescrição: {copy['descricao']}\nTrecho:\n{trecho}")
            if not v["aprovado"]:
                st["log"].append(f"rejeitado: {copy['titulo']} ({v.get('motivo')})")
                continue
            titulo = v.get("titulo_corrigido") or copy["titulo"]
            arq = f"{pasta}/{i:02d}_{c['tipo']}.mp4"
            cortar(vid, c, arq)
            slot = proximo_slot(st["ultimo_slot"])
            enviar(arq, titulo, copy["descricao"] + f"\n\nLive completa: https://www.youtube.com/watch?v={vid}",
                   copy["tags"], slot)
            st["ultimo_slot"] = slot.isoformat()
            os.remove(arq)
            st["log"].append(f"agendado {slot:%d/%m %H:%M} UTC: {titulo}")
            print(st["log"][-1])
            salvar(st)
        except Exception:
            traceback.print_exc()
            st["log"].append(f"falha no corte {i}")
    return True

def rodar():
    st = carregar()
    for live in listar_lives(os.environ["CANAL_URL"]):
        vid = live["id"]
        if vid in st["processadas"]:
            continue
        st["tentativas"][vid] = st["tentativas"].get(vid, 0) + 1
        try:
            print("processando:", live.get("title"))
            if processar_live(vid, st) or st["tentativas"][vid] >= 4:
                st["processadas"].append(vid)
        except Exception:
            traceback.print_exc()
        salvar(st)
        break  # 1 live por rodada: respeita a cota diária do YouTube
    salvar(st)

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        print(editor('Responda {"ok":true}'))
    else:
        rodar()
