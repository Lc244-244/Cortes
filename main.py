
import os
import json
import time
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlencode

import requests

# ==================================================
# CONFIGURAÇÕES
# ==================================================

API_KEY = os.getenv("OPUSCLIP_API_KEY", "").strip()
VIDEO_URL = os.getenv("VIDEO_URL", "").strip()

BASE_URL = "https://api.opus.pro/api"

MAX_SHORTS = int(os.getenv("MAX_SHORTS", "5"))
MAX_WAIT_MINUTES = int(os.getenv("MAX_WAIT_MINUTES", "100"))
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "30"))

# Intervalo opcional, em segundos.
# Exemplo: 2433 = 40:33 e 5880 = 1:38:00.
RANGE_START = os.getenv("RANGE_START", "").strip()
RANGE_END = os.getenv("RANGE_END", "").strip()

OUTPUT = Path("saida")
STATE_FILE = Path("estado.json")

OUTPUT.mkdir(exist_ok=True)

SESSION = requests.Session()
SESSION.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json",
    "Accept": "application/json"
})


# ==================================================
# UTILIDADES
# ==================================================

def salvar_estado(dados):
    STATE_FILE.write_text(
        json.dumps(dados, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def requisicao(metodo, endpoint, **kwargs):
    url = BASE_URL + endpoint

    resposta = SESSION.request(
        metodo,
        url,
        timeout=60,
        **kwargs
    )

    if resposta.status_code >= 400:
        texto = resposta.text[:4000]

        if resposta.status_code == 401:
            raise RuntimeError(
                "API_KEY inválida ou não autorizada."
            )

        if resposta.status_code == 403:
            raise RuntimeError(
                "A API recusou o acesso. Verifique se seu plano "
                "possui acesso REST ao OpusClip. "
                "Nenhum download local foi realizado. "
                + texto
            )

        if resposta.status_code == 429:
            raise RuntimeError(
                "Limite de requisições ou créditos atingido: "
                + texto
            )

        raise RuntimeError(
            f"Erro HTTP {resposta.status_code}: {texto}"
        )

    try:
        return resposta.json()
    except ValueError:
        raise RuntimeError(
            "A API retornou uma resposta que não é JSON."
        )


def procurar_valor(objeto, chaves):
    if isinstance(objeto, dict):
        for chave in chaves:
            valor = objeto.get(chave)
            if valor:
                return valor

        for valor in objeto.values():
            encontrado = procurar_valor(valor, chaves)
            if encontrado:
                return encontrado

    elif isinstance(objeto, list):
        for item in objeto:
            encontrado = procurar_valor(item, chaves)
            if encontrado:
                return encontrado

    return None


def extrair_project_id(resposta):
    project_id = procurar_valor(
        resposta,
        ["projectId", "project_id"]
    )

    if not project_id:
        raise RuntimeError(
            "A API não retornou o identificador do projeto: "
            + json.dumps(resposta, ensure_ascii=False)[:2000]
        )

    return str(project_id)


def extrair_lista_cortes(resposta):
    if isinstance(resposta, list):
        return resposta

    if not isinstance(resposta, dict):
        return []

    # Formatos comuns de resposta.
    for chave in ("clips", "list", "contentList"):
        valor = resposta.get(chave)
        if isinstance(valor, list):
            return valor

    data = resposta.get("data")

    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        for chave in ("clips", "list", "contentList"):
            valor = data.get(chave)
            if isinstance(valor, list):
                return valor

    return []


def validar_intervalo():
    if bool(RANGE_START) != bool(RANGE_END):
        raise RuntimeError(
            "Configure RANGE_START e RANGE_END juntos."
        )

    if not RANGE_START:
        return None

    inicio = float(RANGE_START)
    fim = float(RANGE_END)

    if inicio < 0 or fim <= inicio:
        raise RuntimeError("Intervalo de vídeo inválido.")

    return {
        "startSec": inicio,
        "endSec": fim
    }


# ==================================================
# ENVIO AO OPUSCLIP
# ==================================================

def criar_projeto(intervalo):
    curation = {
        "model": "ClipAnything",
        "clipDurations": [[20, 60]],
        "genre": "Gaming, livestream, entertainment",
        "customPrompt": (
            "Encontre momentos engraçados, reações espontâneas, "
            "jogadas surpreendentes, histórias interessantes e "
            "falas que prendam a atenção. Preserve o contexto "
            "original e evite cortes sem sentido."
        ),
        "skipCurate": False
    }

    if intervalo:
        curation["range"] = intervalo

    payload = {
        "videoUrl": VIDEO_URL,
        "curationPref": curation,
        "renderPref": {
            "layoutAspectRatio": "portrait",
            "quickstartConfig": {
                "enableRemoveFillerWords": False
            }
        },
        "importPreference": {
            "sourceLang": "pt"
        }
    }

    print("Enviando link diretamente ao OpusClip...")

    resposta = requisicao(
        "POST",
        "/clip-projects",
        json=payload
    )

    project_id = extrair_project_id(resposta)

    print("Projeto criado:", project_id)

    return project_id, resposta


# ==================================================
# CONSULTA DOS CORTES
# ==================================================

def consultar_cortes(project_id):
    parametros = {
        "q": "findByProjectId",
        "projectId": project_id
    }

    endpoint = (
        "/exportable-clips?"
        + urlencode(parametros)
    )

    resposta = requisicao("GET", endpoint)

    return extrair_lista_cortes(resposta), resposta


def acompanhar_projeto(project_id, estado):
    limite = time.time() + MAX_WAIT_MINUTES * 60

    tentativa = 0

    while time.time() < limite:
        tentativa += 1

        print(
            f"Consultando projeto {project_id} "
            f"(tentativa {tentativa})..."
        )

        cortes, resposta = consultar_cortes(project_id)

        if cortes:
            print("Cortes encontrados:", len(cortes))

            return cortes, resposta

        estado["status"] = "processando"
        estado["ultima_consulta"] = (
            datetime.now(timezone.utc).isoformat()
        )

        salvar_estado(estado)

        print(
            "Ainda não há cortes disponíveis. "
            f"Nova consulta em {POLL_SECONDS} segundos."
        )

        time.sleep(POLL_SECONDS)

    raise RuntimeError(
        "Tempo máximo de acompanhamento atingido. "
        "O projeto continua registrado no OpusClip. "
        "Execute novamente em modo de consulta para verificar."
    )


# ==================================================
# SALVAMENTO DOS RESULTADOS
# ==================================================

def salvar_resultados(project_id, cortes, resposta_api):
    selecionados = cortes[:MAX_SHORTS]

    resultado = {
        "project_id": project_id,
        "total_encontrado": len(cortes),
        "total_selecionado": len(selecionados),
        "cortes": selecionados,
        "resposta_api": resposta_api
    }

    destino = OUTPUT / "cortes_opusclip.json"

    destino.write_text(
        json.dumps(
            resultado,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    return selecionados


# ==================================================
# EXECUÇÃO PRINCIPAL
# ==================================================

def main():
    estado = {
        "status": "iniciando",
        "data": datetime.now(timezone.utc).isoformat(),
        "video_url": VIDEO_URL,
        "project_id": None,
        "cortes": [],
        "publicacao_automatica": False
    }

    salvar_estado(estado)

    if not API_KEY:
        raise RuntimeError(
            "Configure OPUSCLIP_API_KEY nos Secrets do GitHub."
        )

    if not VIDEO_URL:
        raise RuntimeError(
            "Configure VIDEO_URL nos Secrets ou Variables."
        )

    intervalo = validar_intervalo()

    try:
        project_id, resposta = criar_projeto(intervalo)

        estado["project_id"] = project_id
        estado["resposta_criacao"] = resposta
        estado["status"] = "enviado"

        salvar_estado(estado)

        cortes, resposta_api = acompanhar_projeto(
            project_id,
            estado
        )

        selecionados = salvar_resultados(
            project_id,
            cortes,
            resposta_api
        )

        estado["status"] = "concluido"
        estado["total_cortes"] = len(selecionados)
        estado["cortes"] = selecionados
        estado["arquivo_resultados"] = (
            "saida/cortes_opusclip.json"
        )

        salvar_estado(estado)

        print("\nPRODUÇÃO CONCLUÍDA.")
        print("Projeto:", project_id)
        print("Cortes encontrados:", len(cortes))
        print("Cortes selecionados:", len(selecionados))
        print("Resultados salvos em saida/.")
        print("Nenhum vídeo foi publicado automaticamente.")

    except Exception as erro:
        estado["status"] = "falhou"
        estado["erro"] = str(erro)

        salvar_estado(estado)

        print("\nERRO NA PRODUÇÃO:")
        print(str(erro))

        raise


if __name__ == "__main__":
    main()
