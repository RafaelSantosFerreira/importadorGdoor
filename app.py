from __future__ import annotations

import threading

from flask import Flask, jsonify, render_template, request

import progresso
from ajuste_saldo import ajustar as ajustar_saldo
from ajuste_saldo import consultar as consultar_saldo
from backup_service import fazer_backup, listar_backups
from config import CONGELADO, RECURSOS_DIR
from consulta import buscar_estoque, executar_select
from conexao_store import carregar as carregar_conexao
from conexao_store import salvar as salvar_conexao
from csv_origem import ler_cabecalho_e_amostra
from db import listar_campos_estoque, listar_valores_distintos, testar_conexao
from diferenca_preco import aplicar_diferencas_preco, buscar_diferencas_preco
from diferenca_saldo import aplicar_diferencas_saldo, buscar_diferencas_saldo
from faltantes import buscar_faltantes
from inserir_por_ncm import aplicar as aplicar_inserir_ncm
from inserir_por_ncm import previa as previa_inserir_ncm
from validacao_barras import definir as definir_validacao
from validacao_barras import status as status_validacao
from mapeamento_store import aplicar_sugestao, carregar as carregar_mapeamento
from mapeamento_store import salvar as salvar_mapeamento

app = Flask(
    __name__,
    template_folder=str(RECURSOS_DIR / "templates"),
    static_folder=str(RECURSOS_DIR / "static"),
)
_job_lock = threading.Lock()


@app.get("/")
def index():
    return render_template("conexao.html", ativo="conexao")


@app.get("/depara")
def depara():
    return render_template("mapeamento.html", ativo="depara")


@app.get("/importacao")
def importacao():
    return render_template("importacao.html", ativo="importacao")


@app.get("/consulta")
def consulta():
    return render_template("consulta.html", ativo="consulta")


# ---- Conexão ----
@app.get("/api/conexao")
def api_conexao_get():
    data = carregar_conexao()
    # não esconde senha na rede local do migrador; UI precisa editar
    return jsonify({"ok": True, **data})


@app.post("/api/conexao")
def api_conexao_post():
    payload = request.get_json(force=True) or {}
    data = salvar_conexao(payload)
    return jsonify({"ok": True, **data})


@app.post("/api/conexao/testar")
def api_conexao_testar():
    payload = request.get_json(force=True) or {}
    cfg = carregar_conexao()
    if payload:
        cfg = {**cfg, **payload}
        if payload.get("port") is not None:
            cfg["port"] = int(payload["port"])
    try:
        result = testar_conexao(cfg)
        return jsonify(result)
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e)}), 400


# ---- Origem / Destino / De-para ----
@app.get("/api/origem")
def api_origem():
    csv_path = request.args.get("csv") or None
    try:
        data = ler_cabecalho_e_amostra(csv_path)
        return jsonify({"ok": True, **data})
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e)}), 400


@app.get("/api/destino")
def api_destino():
    try:
        campos = listar_campos_estoque()
        return jsonify({"ok": True, "tabela": "ESTOQUE", "campos": campos})
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e)}), 500


@app.get("/api/destino/<campo>/valores")
def api_destino_valores(campo: str):
    try:
        valores = listar_valores_distintos(campo)
        return jsonify(
            {
                "ok": True,
                "tabela": "ESTOQUE",
                "campo": campo.upper(),
                "valores": valores,
                "total": len(valores),
            }
        )
    except ValueError as e:
        return jsonify({"ok": False, "erro": str(e)}), 400
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e)}), 500


@app.get("/api/mapeamento")
def api_mapeamento_get():
    data = carregar_mapeamento()
    return jsonify({"ok": True, **data})


@app.post("/api/mapeamento")
def api_mapeamento_post():
    payload = request.get_json(force=True) or {}
    # sincroniza csv da conexão se não veio no payload
    if not payload.get("csv"):
        payload["csv"] = carregar_conexao().get("csv")
    data = salvar_mapeamento(payload)
    return jsonify({"ok": True, **data})


@app.post("/api/mapeamento/sugerir")
def api_mapeamento_sugerir():
    payload = request.get_json(force=True) or {}
    colunas = payload.get("colunas") or []
    if not colunas:
        origem = ler_cabecalho_e_amostra(payload.get("csv"))
        colunas = [c["nome"] for c in origem["colunas"]]
    sugestao = aplicar_sugestao(colunas)
    return jsonify({"ok": True, **sugestao})


# ---- Comparação / Importação / Progresso ----
@app.get("/api/progresso")
def api_progresso():
    return jsonify({"ok": True, **progresso.snapshot()})


def _iniciar_job(nome: str, mensagem: str, alvo) -> tuple[bool, str]:
    with _job_lock:
        atual = progresso.snapshot()
        if atual.get("rodando"):
            return False, "Já existe uma operação em andamento."
        progresso.reset(nome, mensagem)
    threading.Thread(target=alvo, daemon=True).start()
    return True, "ok"


@app.post("/api/consulta/estoque")
def api_consulta_estoque():
    payload = request.get_json(force=True) or {}
    try:
        return jsonify(buscar_estoque(payload.get("termo", ""), payload.get("limite")))
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e) or type(e).__name__}), 400


@app.post("/api/consulta/sql")
def api_consulta_sql():
    payload = request.get_json(force=True) or {}
    try:
        return jsonify(executar_select(payload.get("sql", ""), payload.get("limite")))
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e) or type(e).__name__}), 400


@app.post("/api/saldo/produto")
def api_saldo_produto():
    """Só leitura: saldo atual de um produto, para a tela conferir antes."""
    payload = request.get_json(force=True, silent=True) or {}
    try:
        return jsonify(consultar_saldo(payload.get("codigo", "")))
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e) or type(e).__name__}), 400


@app.post("/api/saldo/ajustar")
def api_saldo_ajustar():
    """Grava QTD de UM produto. COMMIT só se afetar 1 linha."""
    payload = request.get_json(force=True, silent=True) or {}
    try:
        return jsonify(ajustar_saldo(payload.get("codigo", ""), payload.get("valor")))
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e) or type(e).__name__}), 400


@app.get("/api/validacao-barras")
def api_validacao_barras():
    try:
        return jsonify(status_validacao())
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e) or type(e).__name__}), 500


@app.post("/api/validacao-barras")
def api_validacao_barras_definir():
    payload = request.get_json(force=True) or {}
    if "ativo" not in payload:
        return jsonify({"ok": False, "erro": "Informe 'ativo'."}), 400
    try:
        return jsonify(definir_validacao(bool(payload["ativo"])))
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e) or type(e).__name__}), 500


@app.post("/api/saldo/diferencas")
def api_saldo_diferencas():
    """Só leitura: lista QTD <> qtd_atual casando por id_identificador."""

    def worker():
        try:
            progresso.finish(buscar_diferencas_saldo())
        except Exception as e:
            progresso.finish(erro=str(e) or type(e).__name__)

    ok, msg = _iniciar_job("dif_saldo", "Buscando diferenças de saldo…", worker)
    if not ok:
        return jsonify({"ok": False, "erro": msg}), 409
    return jsonify({"ok": True, "started": True})


@app.post("/api/saldo/diferencas/aplicar")
def api_saldo_diferencas_aplicar():
    payload = request.get_json(force=True) or {}
    dry_run = bool(payload.get("dry_run", True))

    def worker():
        try:
            progresso.finish(aplicar_diferencas_saldo(dry_run=dry_run))
        except Exception as e:
            progresso.finish(erro=str(e) or type(e).__name__)

    titulo = "Simulando saldo do CSV…" if dry_run else "Gravando saldo do CSV…"
    ok, msg = _iniciar_job("dif_saldo_aplicar", titulo, worker)
    if not ok:
        return jsonify({"ok": False, "erro": msg}), 409
    return jsonify({"ok": True, "started": True, "dry_run": dry_run})


@app.post("/api/faltantes")
def api_faltantes():
    """Só leitura: códigos do CSV que não existem no ESTOQUE."""

    def worker():
        try:
            progresso.finish(buscar_faltantes())
        except Exception as e:
            progresso.finish(erro=str(e) or type(e).__name__)

    ok, msg = _iniciar_job("faltantes", "Procurando códigos que faltam no banco…", worker)
    if not ok:
        return jsonify({"ok": False, "erro": msg}), 409
    return jsonify({"ok": True, "started": True})


@app.get("/api/backup")
def api_backup_listar():
    return jsonify({"ok": True, "backups": listar_backups()})


@app.post("/api/backup")
def api_backup():
    """Gera um .fbk do banco configurado, com o servidor ligado."""

    def worker():
        try:
            progresso.finish(fazer_backup())
        except Exception as e:
            progresso.finish(erro=str(e) or type(e).__name__)

    ok, msg = _iniciar_job("backup", "Gerando backup do banco…", worker)
    if not ok:
        return jsonify({"ok": False, "erro": msg}), 409
    return jsonify({"ok": True, "started": True})


def _escolhas(payload: dict) -> dict[str, str]:
    """{codigo_csv: codigo_modelo} escolhidos na tela para itens sem modelo."""
    bruto = payload.get("escolhas") or {}
    if not isinstance(bruto, dict):
        return {}
    return {str(k).strip(): str(v).strip() for k, v in bruto.items() if str(v or "").strip()}


@app.post("/api/faltantes/ncm/previa")
def api_faltantes_ncm_previa():
    """Só leitura: faltantes do CSV e o produto modelo (mesmo NCM) de cada um."""
    escolhas = _escolhas(request.get_json(force=True, silent=True) or {})

    def worker():
        try:
            progresso.finish(previa_inserir_ncm(escolhas))
        except Exception as e:
            progresso.finish(erro=str(e) or type(e).__name__)

    ok, msg = _iniciar_job("ncm_previa", "Procurando modelos por NCM…", worker)
    if not ok:
        return jsonify({"ok": False, "erro": msg}), 409
    return jsonify({"ok": True, "started": True})


@app.post("/api/faltantes/ncm/aplicar")
def api_faltantes_ncm_aplicar():
    payload = request.get_json(force=True, silent=True) or {}
    dry_run = bool(payload.get("dry_run", True))
    escolhas = _escolhas(payload)

    def worker():
        try:
            progresso.finish(aplicar_inserir_ncm(dry_run=dry_run, escolhas=escolhas))
        except Exception as e:
            progresso.finish(erro=str(e) or type(e).__name__)

    titulo = "Simulando inserção dos faltantes…" if dry_run else "Inserindo faltantes…"
    ok, msg = _iniciar_job("ncm_aplicar", titulo, worker)
    if not ok:
        return jsonify({"ok": False, "erro": msg}), 409
    return jsonify({"ok": True, "started": True, "dry_run": dry_run})


@app.post("/api/preco/diferencas")
def api_preco_diferencas():
    """Só leitura: lista PRECO_VENDA <> prc_venda casando por id_identificador."""

    def worker():
        try:
            progresso.finish(buscar_diferencas_preco())
        except Exception as e:
            progresso.finish(erro=str(e) or type(e).__name__)

    ok, msg = _iniciar_job("dif_preco", "Buscando diferenças de preço…", worker)
    if not ok:
        return jsonify({"ok": False, "erro": msg}), 409
    return jsonify({"ok": True, "started": True})


@app.post("/api/preco/diferencas/aplicar")
def api_preco_diferencas_aplicar():
    payload = request.get_json(force=True) or {}
    dry_run = bool(payload.get("dry_run", True))

    def worker():
        try:
            progresso.finish(aplicar_diferencas_preco(dry_run=dry_run))
        except Exception as e:
            progresso.finish(erro=str(e) or type(e).__name__)

    titulo = "Simulando preços do CSV…" if dry_run else "Gravando preços do CSV…"
    ok, msg = _iniciar_job("dif_preco_aplicar", titulo, worker)
    if not ok:
        return jsonify({"ok": False, "erro": msg}), 409
    return jsonify({"ok": True, "started": True, "dry_run": dry_run})


if __name__ == "__main__":
    if CONGELADO:
        # .exe: sem debug/reloader (não funcionam empacotados) e abre o navegador.
        import webbrowser

        url = "http://127.0.0.1:5050"
        print(f"Migrador Gdoor rodando em {url} — feche esta janela para encerrar.")
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
        app.run(host="127.0.0.1", port=5050, debug=False)
    else:
        app.run(host="127.0.0.1", port=5050, debug=True)
