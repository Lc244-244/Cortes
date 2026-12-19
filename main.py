import os
import re
import json
import subprocess
import tempfile
from pathlib import Path
from datetime import datetime, timezone

from google import genai
from google.genai import types


# ==================================================
# CONFIGURAÇÕES
# ==================================================

VIDEO_URL = os.getenv("VIDEO_URL", "").strip()
API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

MAX_SHORTS = int(os.getenv("MAX_SHORTS", "2"))
MIN_SECONDS = 20
MAX_SECONDS = 60

OUTPUT = Path("saida")
STATE_FILE = Path("estado.json")

OUTPUT.mkdir(exist_ok=True)


# ==================================================
# ESTADO E UTILIDADES
# ==================================================

def salvar_estado(dados):
    STATE_FILE.write_text(
        json.dumps(dados, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def executar(args, capture=True):
    resultado = subprocess.run(
        args,
        text=True,
        capture_output=capture
    )

    if resultado.returncode != 0:
        erro = resultado.stderr[-4000:] if resultado.stderr else (
            "Erro desconhecido"
        )
        raise RuntimeError(erro)

    return resultado


def comando_ytdlp():
    return [
        "yt-dlp",
        "--js-runtimes", "node",
        "--remote-components", "ejs:github",
        "--extractor-retries", "3",
        "--retries", "3",
        "--socket-timeout", "30"
    ]


def tempo_segundos(valor):
    partes = valor.replace(",", ".").split(":")

    if len(partes) == 3:
        return (
            int(partes[0]) * 3600
            + int(partes[1]) * 60
            + float(partes[2])
        )

    if len(partes) == 2:
        return int(partes[0]) * 60 + float(partes[1])

    raise ValueError("Timestamp inválido: " + valor)


def timestamp_srt(segundos):
    horas = int(segundos // 3600)
    minutos = int((segundos % 3600) // 60)
    segundos_restantes = segundos % 60

    return (
        f"{horas:02}:{minutos:02}:"
        f"{segundos_restantes:06.3f}".replace(".", ",")
    )


# ==================================================
# LEGENDAS
# ==================================================

def baixar_legendas(video_id, pasta):
    executar(
        comando_ytdlp() + [
            "--skip-download",
            "--write-auto-subs",
            "--write-subs",
            "--sub-langs", "pt.*,pt",
            "--sub-format", "vtt",
            "-o", str(pasta / "legenda"),
            f"https://www.youtube.com/watch?v={video_id}"
        ]
    )

    arquivos = sorted(pasta.glob("legenda*.vtt"))

    if not arquivos:
        raise RuntimeError(
            "Não foram encontradas legendas em português."
        )

    conteudo = arquivos[0].read_text(
        encoding="utf-8",
        errors="replace"
    )

    padrao = re.compile(
        r"(\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}\s*-->\s*"
        r"(\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}"
    )

    segmentos = []
    atual = None

    for linha in conteudo.splitlines():
        linha = linha.strip()

        if "-->" in linha and padrao.search(linha):
            partes = linha.split("-->")
            inicio = tempo_segundos(partes[0].strip())
            fim = tempo_segundos(
                partes[1].strip().split()[0]
            )

            atual = (inicio, fim)
            continue

        if atual and linha and not linha.startswith(
            ("WEBVTT", "Kind:", "Language:", "NOTE")
        ):
            texto = re.sub(r"<[^>]*>", "", linha)
            texto = re.sub(r"&amp;", "&", texto)
            texto = re.sub(r"&lt;", "<", texto)
            texto = re.sub(r"&gt;", ">", texto)
            texto = re.sub(r"\s+", " ", texto).strip()

            if texto:
                segmentos.append({
                    "inicio": atual[0],
                    "fim": atual[1],
                    "texto": texto
                })

            atual = None

    if not segmentos:
        raise RuntimeError("Legendas vazias ou ilegíveis.")

    return segmentos


# ==================================================
# ANÁLISE COM GEMINI
# ==================================================

def selecionar_cortes(segmentos, duracao):
    cliente = genai.Client(api_key=API_KEY)

    blocos = []
    bloco = []
    limite = 0

    for segmento in segmentos:
        linha = (
            f"[{segmento['inicio']:.2f} - "
            f"{segmento['fim']:.2f}] "
            f"{segmento['texto']}"
        )

        if limite + len(linha) > 18000 and bloco:
            blocos.append("\n".join(bloco))
            bloco = []
            limite = 0

        bloco.append(linha)
        limite += len(linha)

    if bloco:
        blocos.append("\n".join(bloco))

    candidatos = []

    for numero, texto in enumerate(blocos, start=1):
        print(f"Analisando bloco {numero}/{len(blocos)}...")

        prompt = f"""
Você é um editor profissional de vídeos curtos.

Analise esta transcrição de uma live.

Encontre os melhores momentos que funcionem sozinhos.

Priorize:
- Momentos engraçados e espontâneos.
- Reações surpreendentes.
- Histórias interessantes.
- Opiniões fortes sem distorção.
- Momentos emocionantes.
- Interações que prendam a atenção.

Escolha no máximo 3 candidatos.

Cada corte deve ter entre 20 e 60 segundos.

Os tempos precisam estar dentro dos timestamps fornecidos.

Não invente falas nem acontecimentos.
Não escolha trechos sem conteúdo interessante.

Responda SOMENTE JSON neste formato:

{{
  "cortes": [
    {{
      "inicio": 100.0,
      "fim": 145.0,
      "motivo": "Descrição do momento"
    }}
  ]
}}

TRANSCRIÇÃO:
{texto}
"""

        resposta = cliente.models.generate_content(
            model=MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json"
            )
        )

        if not resposta.text:
            continue

        dados = json.loads(resposta.text)
        candidatos.extend(dados.get("cortes", []))

    validos = []

    for corte in candidatos:
        try:
            inicio = float(corte["inicio"])
            fim = float(corte["fim"])

            if (
                inicio >= 0
                and fim > inicio
                and MIN_SECONDS <= fim - inicio <= MAX_SECONDS
                and fim <= duracao
            ):
                validos.append({
                    "inicio": inicio,
                    "fim": fim,
                    "motivo": str(corte.get("motivo", ""))
                })

        except (KeyError, TypeError, ValueError):
            continue

    validos.sort(key=lambda x: x["inicio"])

    selecionados = []

    for corte in validos:
        sobrepoe = any(
            corte["inicio"] < outro["fim"]
            and corte["fim"] > outro["inicio"]
            for outro in selecionados
        )

        if not sobrepoe:
            selecionados.append(corte)

        if len(selecionados) >= MAX_SHORTS:
            break

    if not selecionados:
        raise RuntimeError(
            "O Gemini não encontrou cortes válidos."
        )

    return selecionados


# ==================================================
# CRIAÇÃO DAS LEGENDAS DOS CORTES
# ==================================================

def criar_legenda(segmentos, inicio, fim, destino):
    linhas = []
    indice = 1

    for segmento in segmentos:
        ini = max(segmento["inicio"], inicio)
        end = min(segmento["fim"], fim)

        if end <= ini:
            continue

        linhas.extend([
            str(indice),
            (
                f"{timestamp_srt(ini - inicio)} --> "
                f"{timestamp_srt(end - inicio)}"
            ),
            segmento["texto"],
            ""
        ])

        indice += 1

    if not linhas:
        raise RuntimeError("Não há legendas para este corte.")

    destino.write_text(
        "\n".join(linhas),
        encoding="utf-8"
    )


# ==================================================
# RENDERIZAÇÃO DOS VÍDEOS
# ==================================================

def renderizar(video, segmentos, corte, numero, pasta):
    inicio = corte["inicio"]
    fim = corte["fim"]

    legenda = pasta / f"corte_{numero}.srt"

    criar_legenda(
        segmentos,
        inicio,
        fim,
        legenda
    )

    destino = OUTPUT / f"short_{numero:02}.mp4"

    legenda_ffmpeg = str(legenda.resolve())
    legenda_ffmpeg = legenda_ffmpeg.replace("\\", "/")
    legenda_ffmpeg = legenda_ffmpeg.replace(":", r"\:")

    filtro = (
        "scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,"
        f"subtitles='{legenda_ffmpeg}':"
        "force_style='FontName=Arial,FontSize=17,"
        "Bold=1,Outline=2,Shadow=1,"
        "Alignment=2,MarginV=150'"
    )

    executar([
        "ffmpeg",
        "-y",
        "-ss", str(inicio),
        "-i", str(video),
        "-t", str(fim - inicio),
        "-vf", filtro,
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "23",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        str(destino)
    ])

    if not destino.exists() or destino.stat().st_size < 100000:
        raise RuntimeError(
            f"Arquivo inválido: {destino}"
        )

    resultado = executar([
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(destino)
    ])

    duracao_final = float(resultado.stdout.strip())

    if not 15 <= duracao_final <= 65:
        raise RuntimeError(
            f"Duração inesperada no corte {numero}."
        )

    return destino


# ==================================================
# EXECUÇÃO PRINCIPAL
# ==================================================

def main():
    estado = {
        "status": "iniciando",
        "data": datetime.now(timezone.utc).isoformat(),
        "video_url": VIDEO_URL,
        "cortes": [],
        "publicacao_automatica": False
    }

    salvar_estado(estado)

    try:
        if not VIDEO_URL:
            raise RuntimeError(
                "Configure o segredo VIDEO_URL no GitHub."
            )

        if not API_KEY:
            raise RuntimeError(
                "Configure o segredo GEMINI_API_KEY no GitHub."
            )

        # Limpa resultados antigos para não misturar execuções.
        for arquivo in OUTPUT.glob("short_*.mp4"):
            arquivo.unlink()

        with tempfile.TemporaryDirectory() as temporario:
            pasta = Path(temporario)

            print("Verificando vídeo...")

            info = json.loads(
                executar(
                    comando_ytdlp() + [
                        "--dump-single-json",
                        "--no-warnings",
                        VIDEO_URL
                    ]
                ).stdout
            )

            video_id = info.get("id")
            duracao = float(info.get("duration") or 0)
            titulo = info.get("title", "Vídeo sem título")

            if not video_id or duracao <= 0:
                raise RuntimeError(
                    "Não foi possível validar o vídeo."
                )

            if duracao > 6 * 3600:
                raise RuntimeError(
                    "Vídeo maior que o limite de 6 horas."
                )

            estado["titulo_origem"] = titulo
            estado["duracao_origem_segundos"] = duracao
            salvar_estado(estado)

            print("Baixando legendas...")

            segmentos = baixar_legendas(
                video_id,
                pasta
            )

            print("Analisando os melhores momentos...")

            cortes = selecionar_cortes(
                segmentos,
                duracao
            )

            print("Baixando vídeo autorizado...")

            executar(
                comando_ytdlp() + [
                    "-f",
                    "bv*[height<=1080]+ba/b[height<=1080]",
                    "--merge-output-format", "mp4",
                    "-o", str(pasta / "video.%(ext)s"),
                    VIDEO_URL
                ]
            )

            encontrados = list(pasta.glob("video.*"))

            encontrados = [
                arquivo for arquivo in encontrados
                if arquivo.suffix.lower() in (
                    ".mp4", ".mkv", ".webm"
                )
            ]

            if not encontrados:
                raise RuntimeError(
                    "Download do vídeo não encontrado."
                )

            arquivo_video = encontrados[0]

            print("Produzindo cortes...")

            for numero, corte in enumerate(cortes, start=1):
                caminho = renderizar(
                    arquivo_video,
                    segmentos,
                    corte,
                    numero,
                    pasta
                )

                estado["cortes"].append({
                    "arquivo": str(caminho),
                    "inicio": corte["inicio"],
                    "fim": corte["fim"],
                    "motivo": corte["motivo"],
                    "status": "gerado_para_revisao"
                })

                salvar_estado(estado)

        estado["status"] = "concluido_para_revisao"
        estado["total_cortes"] = len(estado["cortes"])

        salvar_estado(estado)

        print("PRODUÇÃO CONCLUÍDA.")
        print(f"Cortes gerados: {len(estado['cortes'])}")
        print("Arquivos disponíveis em saida/.")
        print("Nenhum vídeo foi publicado.")

    except Exception as erro:
        estado["status"] = "falhou"
        estado["erro"] = str(erro)

        salvar_estado(estado)

        print("ERRO NA PRODUÇÃO:")
        print(str(erro))

        raise


if __name__ == "__main__":
    main()
