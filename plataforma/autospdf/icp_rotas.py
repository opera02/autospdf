"""Rotas da administração das raízes ICP-Brasil (SIG-07, ADR 84). Só com login de quem administra a instalação: uma chave de API
não muda em quem a plataforma confia. O resultado da conferência sai pela operação `validar_assinaturas`, igual na tela, na API e no MCP."""
from __future__ import annotations

from typing import Callable, Literal

from fastapi import Depends, FastAPI, File, Form, UploadFile
from pydantic import BaseModel, Field

from . import icp_guarda, icp_rede
from .autorizacao import Principal
from .icp_brasil import Indisponivel


class PedidoPacote(BaseModel):
    pacote: Literal["vigente", "completa"]


class PedidoAceite(BaseModel):
    raizes: list[str] = Field(max_length=200)


class PedidoSituacao(BaseModel):
    situacao: Literal["confiavel", "retirada"]


class PedidoConfiguracao(BaseModel):
    internet: bool


def registrar_icp(app: FastAPI, E: Callable, administra: Callable, erro_api: type[Exception], auditar: Callable, auditar_isolado: Callable) -> None:
    def _ler(arquivo: UploadFile, maximo: int) -> bytes:
        try:
            dados = arquivo.file.read(maximo + 1)
        finally:
            arquivo.file.close()
        if len(dados) > maximo:
            raise erro_api(413, "arquivo_grande", f"O arquivo passa do limite de {maximo // (1024 * 1024)} MB.")
        return dados

    def _propor(p: Principal, dados: bytes, publicado: str, cadeia: str, origem: str) -> dict:
        try:
            with E().banco.conexao() as c:
                r = icp_guarda.propor(c, dados, publicado, cadeia, origem, p.usuario_id)
                auditar(c, p, "icp.propor_raizes", "icp_proposta", r["id"], detalhe={
                    "origem": origem, "cadeia": cadeia, "sha512": r["sha512"], "sha512_conferido": r["sha512_conferido"],
                    "novas": sum(x["mudanca"] == "nova" for x in r["raizes"])})
            return r
        except icp_guarda.ErroProposta as e:
            auditar_isolado(p, "icp.propor_raizes", None, None, "negado", {"origem": origem, "cadeia": cadeia, "motivo": e.codigo})
            raise erro_api(e.status, e.codigo, e.mensagem) from None

    @app.get("/api/v1/admin/icp")
    def icp_situacao(p: Principal = Depends(administra)):
        with E().banco.conexao() as c:
            r, ligada = icp_guarda.situacao(c), icp_guarda.internet_ligada(c)
        enderecos = E().icp.enderecos() if E().icp else None
        return r | {"internet": {"instalada": E().icp is not None, "disponivel": enderecos is not None, "ligada": ligada, "enderecos": enderecos or []}}

    @app.post("/api/v1/admin/icp/propostas", status_code=201)
    def icp_propor(arquivo: UploadFile = File(...), sha512: str = Form("", max_length=1000), cadeia: Literal["icp", "govbr"] = Form("icp"),
                   p: Principal = Depends(administra)):
        return _propor(p, _ler(arquivo, icp_guarda.MAX_PACOTE), sha512, cadeia, "arquivo")

    @app.post("/api/v1/admin/icp/propostas/buscar", status_code=201)
    def icp_buscar(corpo: PedidoPacote, p: Principal = Depends(administra)):
        with E().banco.conexao() as c:
            ligada = icp_guarda.internet_ligada(c)
        if not ligada or E().icp is None:
            raise erro_api(409, "internet_desligada", "A busca pela internet está desligada. Envie o pacote por arquivo ou ligue a busca.")
        try:
            dados, publicado = E().icp.pacote(corpo.pacote)
        except Indisponivel as e:
            auditar_isolado(p, "icp.propor_raizes", None, None, "falha", {"origem": "internet", "motivo": "indisponivel"})
            raise erro_api(503, "busca_indisponivel", f"Não foi possível buscar o pacote do ITI: {e}.") from None
        return _propor(p, dados, publicado or "-", "icp", "internet")

    @app.post("/api/v1/admin/icp/propostas/{proposta_id}/aceitar")
    def icp_aceitar(proposta_id: str, corpo: PedidoAceite, p: Principal = Depends(administra)):
        try:
            with E().banco.conexao() as c:
                r = icp_guarda.aceitar(c, proposta_id, corpo.raizes, p.usuario_id)
                auditar(c, p, "icp.aceitar_raizes", "icp_proposta", proposta_id, detalhe=r)
            return r
        except icp_guarda.ErroProposta as e:
            raise erro_api(e.status, e.codigo, e.mensagem) from None

    @app.post("/api/v1/admin/icp/propostas/{proposta_id}/recusar")
    def icp_recusar(proposta_id: str, p: Principal = Depends(administra)):
        try:
            with E().banco.conexao() as c:
                r = icp_guarda.recusar(c, proposta_id, p.usuario_id)
                auditar(c, p, "icp.recusar_raizes", "icp_proposta", proposta_id, detalhe={"origem": r["origem"], "sha512": r["sha512"]})
            return {"recusada": True}
        except icp_guarda.ErroProposta as e:
            raise erro_api(e.status, e.codigo, e.mensagem) from None

    @app.post("/api/v1/admin/icp/raizes/{raiz_id}/situacao")
    def icp_situacao_raiz(raiz_id: str, corpo: PedidoSituacao, p: Principal = Depends(administra)):
        try:
            with E().banco.conexao() as c:
                r, antes = icp_guarda.mudar_situacao(c, raiz_id, corpo.situacao)
                auditar(c, p, "icp.situacao_raiz", "icp_raiz", raiz_id, detalhe={"raiz": r["nome"], "sha256": r["sha256"], "situacao": corpo.situacao, "situacao_antes": antes})
            return {"situacao": corpo.situacao}
        except icp_guarda.ErroProposta as e:
            raise erro_api(e.status, e.codigo, e.mensagem) from None

    @app.post("/api/v1/admin/icp/lcrs", status_code=201)
    def icp_importar_lcr(arquivo: UploadFile = File(...), p: Principal = Depends(administra)):
        dados = _ler(arquivo, icp_rede.MAX_LCR)
        try:
            with E().banco.conexao() as c:
                r = icp_guarda.importar_lcr(c, dados)
                auditar(c, p, "icp.importar_lcr", "icp_lcr", r["id"], detalhe={"autoridade": r["emissor_nome"], "sha256": r["sha256"]})
            return {"id": str(r["id"]), "emissor": r["emissor_nome"], "emitida_em": r["emitida_em"].isoformat(), "vence_em": r["vence_em"].isoformat()}
        except icp_guarda.LcrInvalida as e:
            auditar_isolado(p, "icp.importar_lcr", None, None, "negado", {"motivo": "lcr_invalida"})
            raise erro_api(422, "lcr_invalida", str(e)) from None

    @app.delete("/api/v1/admin/icp/lcrs/{lcr_id}")
    def icp_remover_lcr(lcr_id: str, p: Principal = Depends(administra)):
        with E().banco.conexao() as c:
            r = c.execute("DELETE FROM icp_lcrs WHERE id::text = %s RETURNING emissor_nome, sha256", (lcr_id,)).fetchone()
            if r is None:
                raise erro_api(404, "nao_encontrado", "Esta lista não está guardada aqui.")
            auditar(c, p, "icp.remover_lcr", "icp_lcr", lcr_id, detalhe={"autoridade": r["emissor_nome"], "sha256": r["sha256"]})
        return {"removida": True}

    @app.post("/api/v1/admin/icp/configuracao")
    def icp_configurar(corpo: PedidoConfiguracao, p: Principal = Depends(administra)):
        if corpo.internet and E().icp is None:
            raise erro_api(409, "servico_nao_instalado", "O serviço que busca na internet não está instalado neste servidor. Veja o guia de instalação.")
        with E().banco.conexao() as c:
            antes = icp_guarda.configurar(c, corpo.internet, p.usuario_id)
            auditar(c, p, "icp.configurar", detalhe={"internet": corpo.internet, "internet_antes": antes})
        return {"internet": corpo.internet}
