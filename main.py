"""Cortes de lives 100% gratuito: Gemini (plano grátis) + legendas automáticas do YouTube + GitHub Actions.
Agentes: Curador, Editor-chefe, Redator, Revisor e Publicador. Aceita vários canais."""
import os, re, sys, json, time, shlex, subprocess, traceback, datetime as dt
from google import genai
from google.genai import types

CANAIS = [
    "https://www.youtube.com/@LOUDCoringa",
    "https://www.youtube.com/@NobruTV",
    "https://www.youtube.com/@cerol",
]

UTC = dt.timezone.utc
PASTA, ESTADO = "saida", "estado.json"
SHORTS = int(os.getenv("SHORTS_POR_LIVE", 5))
LONGOS = int(os.getenv("LONGOS_POR_LIVE", 1))
MODELO = os.getenv("GEMINI_MODEL", "gemini-flash-latest")
YT = ["yt-dlp"] + shlex.split(os.getenv("YTDLP_EXTRA", ""))
TAG_HTML = r"\x3c[^\x3e]+\x3e"
_cli = None


# ---------- Agentes ----------
class Agente:
    def __init__(self, nome, sistema):
        self.nome = nome
        self.sistema = sistema + "\nResponda SOMENTE com JSON válido."

    def __call__(self, prompt):
        global _cli
        _cli = _cli or genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip())
        for t in range(6):
            try:
                r = _cli.models.generate_content(
                    model=MODELO, contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=self.sistema,
                        response_mime_type="application/json"))
                limpo = re.sub(r"^```(?:json)?|```$", "", r.text.strip(), flags=re.M).strip()
                dado = json.loads(limpo)
                time.sleep(5)
                return dado
            except json.JSONDecodeError:
                prompt += "\n\n(Responda apenas JSON válido.)"
            except Exception as e:
                print(f"[{self.nome}] erro: {e} | aguardando")
                time.sleep(20 * (t + 1))
        raise RuntimeError(f"Agente {self.nome} falhou")


curador = Agente(
    "Curador",
    "Você caça os melhores momentos de lives: engraçados, polêmicos, emocionantes ou "
    "informativos, compreensíveis fora do contexto. Shorts: 20-60s. Longos: 3-10min. "
    'Formato: [{"inicio":seg,"fim":seg,"tipo":"short ou longo","motivo":""}]')
editor = Agente(
    "Editor-chefe",
    "Você é editor-chefe de um canal de cortes. Remove sobreposições e escolhe o "
    "melhor conjunto, variando assuntos. Devolva a lista no mesmo formato da entrada.")
redator = Agente(
    "Redator",
    "Escreva título (máx 70 caracteres, atraente e fiel ao conteúdo, sem enganar), "
    'descrição curta e tags para YouTube em português. Formato: {"titulo":"","descricao":"","tags":[]}')
revisor = Agente(
    "Revisor",
    "Revise cortes antes de publicar no YouTube. Reprove se houver: discurso de ódio, "
    "assédio, dados pessoais, sexual explícito, violência gráfica, desinformação perigosa, "
    "título enganoso ou corte que distorce a fala. Em dúvida real, reprove. "
    'Formato: {"aprovado":true,"motivo":"","titulo_corrigido":null}')


# ---------- Ferramentas ----------
def listar_lives(canal, n=5):
    canal = canal.strip().rstrip("/")
    r = subprocess.run(
        YT + ["--flat-playlist", "-J", "--playlist-end", str(n), canal + "/streams"],
        capture_output=True, text=True)
    if r.returncode != 0:
        print(f"Não foi possível listar as lives de {canal}:")
        print(r.stderr[-1000:])
        return []
    entradas = json.loads(r.stdout).get("entries", [])
    lives = [e for e in entradas if e.get("live_status") not in ("is_live", "is_upcoming")]
    print(f"lives encontradas em {canal}: {len(lives)}")
    return lives


def legendas(vid, pasta):
    os.makedirs(pasta, exist_ok=True)
    subprocess.run(YT + [
        "--skip-download", "--write-auto-subs", "--sub-langs", "pt.*,pt",
        "--sub-format", "vtt", "-o", f"{pasta}/leg",
        f"https://www.youtube.com/watch?v={vid}"])
    arqs = [a for a in os.listdir(pasta) if a.endswith(".vtt")]
    if not arqs:
        return []
    ts = re.compile(r"(\d+):(\d+):(\d+\.\d+) --\x3e (\d+):(\d+):(\d+\.\d+)")
    segs = []
    cur = None
    ultimo = ""
    for linha in open(f"{pasta}/{arqs[0]}", encoding="utf-8"):
        m = ts.search(linha)
        if m:
            g = m.groups()
            ini = int(g[0]) * 3600 + int(g[1]) * 60 + float(g[2])
            fim = int(g[3]) * 3600 + int(g[4]) * 60 + float(g[5])
            cur = (ini, fim)
        elif cur and linha.strip() and not linha.startswith(("WEBVTT", "Kind:", "Language:")):
            t = re.sub(TAG_HTML, "", linha).strip()
            if t and t != ultimo:
                segs.append((cur[0], cur[1], t))
                ultimo = t
    return segs


def blocos(segs, minutos=15):
    atual = []
    ini = segs[0][0]
    for s in segs:
        if s[0] - ini > minutos * 60 and atual:
            yield atual
            atual = []
