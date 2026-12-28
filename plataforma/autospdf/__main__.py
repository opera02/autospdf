"""Linha de comando: `autospdf <comando>` (ou `python -m autospdf <comando>`)."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import uuid
from pathlib import Path


def _logs() -> None:
    logging.basicConfig(level=os.environ.get("AUTOSPDF_LOG", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # A httpx e a httpcore registram em INFO/DEBUG a URL de cada pedido de saída: caminhos do Nextcloud (com nomes de
    # pastas e arquivos) e links pré-autenticados do Microsoft. Só avisos e erros, e sem URL.
    for nome in ("httpx", "httpcore"):
        logging.getLogger(nome).setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    entrada = sys.argv[1:] if argv is None else list(argv)
    if entrada[:1] == ["assinador"]:  # opções próprias (--host, --porta); não precisa do banco nem do chaveiro
        _logs()
        from .assinador import principal as assinador

        return assinador(entrada[1:])
    ap = argparse.ArgumentParser(prog="autospdf", description="Plataforma AutosPDF")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("servidor", help="API e interface web")
    s.add_argument("--host", default=os.environ.get("AUTOSPDF_HOST", "0.0.0.0"))
    s.add_argument("--porta", type=int, default=int(os.environ.get("AUTOSPDF_PORTA", "8000")))
    sub.add_parser("trabalhador", help="processa a fila de trabalhos")
    sub.add_parser("assinador", help="serviço do token A3 ligado ao servidor (ADR 65); opções em AUTOSPDF_TOKEN_*", add_help=False)
    w = sub.add_parser("coletor", help="serviço isolado que abre páginas da web para converter em PDF (ADR 70)")
    w.add_argument("--porta", type=int, default=8096)
    icp = sub.add_parser("icp", help="serviço isolado que busca as listas de revogados e as raízes da ICP-Brasil (ADR 84)")
    icp.add_argument("--porta", type=int, default=8097)
    cs = sub.add_parser("consultas", help="serviço isolado que consulta as fontes oficiais de leis e jurisprudência (ADR 92)")
    cs.add_argument("--porta", type=int, default=8098)
    v = sub.add_parser("verificador", help="serviço isolado do PdfCraft")
    v.add_argument("--porta", type=int, default=8090)
    sub.add_parser("migrar", help="aplica migrações do banco")
    tl = sub.add_parser("gerar-tls-interno", help="autoridade interna e certificados para o banco e as plataformas do conjunto (ADR 60)")
    tl.add_argument("--destino", type=Path, required=True, help="diretório dos certificados (a chave da autoridade fica aqui: guarde à parte)")
    tl.add_argument("certificados", nargs="+", metavar="NOME=END1,END2", help="nome do certificado e os nomes ou IPs que ele atende")
    a = sub.add_parser("criar-admin", help="cria um administrador (senha lida de arquivo ou gerada e exibida uma vez)")
    a.add_argument("--email", required=True)
    a.add_argument("--nome", default="Administrador")
    a.add_argument("--senha-arquivo")
    q = sub.add_parser("redefinir-senha", help="gera uma senha provisória para uma conta (exibida uma vez) e encerra as sessões dela")
    q.add_argument("--email", required=True)
    vl = sub.add_parser("vincular-login-unico", help="liga uma conta à identidade dela no provedor OIDC antes do primeiro login, quando "
                        "o provedor não confirma o e-mail (ADR 76)")
    vl.add_argument("--email", required=True, help="e-mail da conta, já cadastrada em Administração → Usuários")
    vl.add_argument("--identificador", required=True, help="o 'sub' da pessoa no provedor, exatamente como ele manda")
    ct = sub.add_parser("confirmar-token", help="confirma o titular de um certificado do token A3 quando a tela exige o operador do "
                        "servidor (ADR 74)")
    ct.add_argument("--certificado", required=True, help="SHA-256 do certificado, como aparece em Administração → Token A3")
    ct.add_argument("--titular", required=True, help="e-mail da conta que ficará como titular")
    sub.add_parser("gerar-chaves", help="cria o chaveiro de chaves mestras")
    rc = sub.add_parser("rotacionar-chave", help="nova chave mestra primária e re-embrulho das chaves de dados (em duas fases com "
                        "vários servidores: acrescenta, espera todos a terem e só então ativa)")
    rc.add_argument("--ativar", metavar="KID", help="conclui uma rotação já iniciada, ativando esta chave")
    rc.add_argument("--esperar", type=int, default=120, help="segundos a esperar que todos os servidores vivos anunciem a chave nova")
    sub.add_parser("verificar-auditoria", help="confere a cadeia de hashes da auditoria")
    sub.add_parser("manutencao", help="uma passada da manutenção: limpa resultados expirados e aplica a retenção da auditoria")
    g = sub.add_parser("gerar-sinteticos", help="gera os PDFs sintéticos de demonstração")
    g.add_argument("destino", type=Path)
    b = sub.add_parser("backup", help="cópia de segurança do banco e dos objetos cifrados (sem o chaveiro)")
    b.add_argument("--destino", type=Path, required=True, help="diretório novo ou vazio")
    r = sub.add_parser("restaurar", help="restaura uma cópia numa instalação vazia e confere tudo com o chaveiro")
    r.add_argument("--origem", type=Path, required=True)
    r.add_argument("--limpar-instalacao-nova", action="store_true",
                   help="aceita instalação recém-iniciada (só o administrador inicial, nenhum documento) e recria o banco vazio")
    r.add_argument("--sem-conferir-objetos", action="store_true", help="não decifra os objetos depois de restaurar")
    co = sub.add_parser("copiar-objetos", help="copia os objetos cifrados entre o disco e o S3 e confere cada um decifrando (ADR 59)")
    co.add_argument("--de", choices=["local", "s3"], required=True)
    co.add_argument("--para", choices=["local", "s3"], required=True)
    mo = sub.add_parser("mover-organizacao", help="leva os objetos de uma organização para o destino dela (residência, ADR 63)")
    mo.add_argument("--organizacao", required=True, help="id ou nome da organização")
    mo.add_argument("--para", help="destino (padrao ou um nome de AUTOSPDF_DESTINOS_ARQUIVO); padrão: o que a organização já usa")
    mo.add_argument("--manter-origem", action="store_true", help="não apaga a cópia da origem depois de conferir no destino novo")
    h = sub.add_parser("saude", help="healthcheck local (usado no contêiner)")
    h.add_argument("--url", help="URL a consultar (padrão: http://127.0.0.1:<AUTOSPDF_PORTA>/saude)")
    h.add_argument("--arquivo", type=Path, help="em vez de URL, exige que este arquivo tenha sido tocado recentemente")
    h.add_argument("--idade", type=int, default=90, help="idade máxima do arquivo, em segundos")
    args = ap.parse_args(argv)
    _logs()

    if args.cmd == "servidor":
        import uvicorn

        from .app import criar_app

        from .tls_interno import opcoes_servidor

        uvicorn.run(criar_app(), host=args.host, port=args.porta, access_log=False, proxy_headers=True,
                    forwarded_allow_ips=os.environ.get("AUTOSPDF_PROXIES_CONFIAVEIS", "127.0.0.1"), **opcoes_servidor())
        return 0
    if args.cmd == "coletor":
        from .coletor import servir as servir_coletor

        servir_coletor(args.porta)
        return 0
    if args.cmd == "icp":
        from .icp_rede import servir as servir_icp

        servir_icp(args.porta)
        return 0
    if args.cmd == "consultas":
        from .consultas.servico import servir as servir_consultas

        servir_consultas(args.porta)
        return 0
    if args.cmd == "verificador":
        from .verificador import servir

        servir(args.porta)
        return 0
    if args.cmd == "gerar-sinteticos":
        from .sinteticos import gerar

        for p in gerar(args.destino):
            print(p)
        return 0
    if args.cmd == "saude":
        if args.arquivo:
            import time

            try:
                return 0 if time.time() - args.arquivo.stat().st_mtime <= args.idade else 1
            except OSError:
                return 1
        import httpx

        from .tls_interno import contexto_cliente, opcoes_servidor

        try:
            tls = bool(opcoes_servidor())
            url = args.url or f"{'https' if tls else 'http'}://127.0.0.1:{os.environ.get('AUTOSPDF_PORTA', '8000')}/saude"
            return 0 if httpx.get(url, timeout=3, verify=contexto_cliente() if tls else True).status_code == 200 else 1
        except Exception:
            return 1
    if args.cmd == "gerar-tls-interno":
        from .tls_interno import gerar

        pedidos: dict[str, list[str]] = {}
        for item in args.certificados:
            nome, _, enderecos = item.partition("=")
            pedidos[nome.strip()] = [e for e in enderecos.split(",") if e.strip()] or [nome.strip()]
        try:
            feitos = gerar(args.destino, pedidos)
        except ValueError as e:
            print(f"erro: {e}", file=sys.stderr)
            return 2
        print(f"autoridade: {args.destino / 'ca.pem'} (a chave ca-chave.pem fica só aqui; guarde-a à parte)")
        for f in feitos:
            print(f"  {f}")
        return 0

    from . import auditoria, contas, db, seguranca
    from .armazenamento import Armazenamento, Chaveiro, ErroDestinos, criar_destino, todos_os_destinos
    from .config import carregar

    cfg = carregar()
    if args.cmd == "gerar-chaves":
        Chaveiro.criar(cfg.arquivo_chaves)
        print(f"chaveiro criado em {cfg.arquivo_chaves}; guarde uma cópia FORA do volume de dados")
        return 0
    if args.cmd == "migrar":
        print("aplicadas:", db.migrar(cfg.url_banco) or "nenhuma")
        return 0
    if args.cmd in ("backup", "restaurar"):
        import json

        from .backup import ErroBackup, conferir_restauracao, fazer_backup, restaurar

        try:
            if args.cmd == "backup":
                r = fazer_backup(cfg.url_banco, todos_os_destinos(cfg), args.destino)
            else:
                r = restaurar(cfg.url_banco, todos_os_destinos(cfg), args.origem, args.limpar_instalacao_nova)
        except (ErroBackup, ErroDestinos) as e:
            print(f"erro: {e}", file=sys.stderr)
            return 2
        banco = db.Banco(cfg.url_banco)
        try:
            if args.cmd == "restaurar" and not args.sem_conferir_objetos:
                if not cfg.arquivo_chaves.exists():
                    print(f"erro: chaveiro não encontrado em {cfg.arquivo_chaves}; restaure-o e rode de novo com a conferência", file=sys.stderr)
                    return 3
                r["conferencia"] = conferir_restauracao(banco, Armazenamento.da_config(cfg, Chaveiro.carregar(cfg.arquivo_chaves)))
            with banco.conexao() as c:
                auditoria.registrar(c, acao=f"backup.{'criar' if args.cmd == 'backup' else 'restaurar'}", resultado="sucesso", canal="cli",
                                    ator_tipo="sistema", detalhe={"tabelas": len(r["tabelas"])})
        finally:
            banco.fechar()
        print(json.dumps(r, ensure_ascii=False, indent=1, default=str))
        if args.cmd == "backup":
            print("ATENÇÃO: o chaveiro não está na cópia. Guarde-o à parte; sem ele a cópia é ilegível.")
        return 0
    db.migrar(cfg.url_banco)
    banco = db.Banco(cfg.url_banco)
    try:
        if args.cmd == "criar-admin":
            senha = Path(args.senha_arquivo).read_text(encoding="utf-8").strip() if args.senha_arquivo else seguranca.gerar_senha()
            uid = uuid.uuid4()
            with banco.conexao() as c:
                c.execute("INSERT INTO usuarios (id, email, nome, senha_hash, papel) VALUES (%s, %s, %s, %s, 'admin')",
                          (uid, args.email.lower(), args.nome, seguranca.hash_senha(senha)))
                auditoria.registrar(c, acao="usuario.criar_admin", resultado="sucesso", canal="cli", ator_tipo="sistema",
                                    objeto_tipo="usuario", objeto_id=uid)
            print(f"administrador criado: {args.email}")
            if not args.senha_arquivo:
                print(f"senha inicial (exibida uma única vez): {senha}")
            return 0
        if args.cmd == "redefinir-senha":
            with banco.conexao() as c:
                u = c.execute("SELECT id, ativo FROM usuarios WHERE email = %s", (args.email.strip().lower(),)).fetchone()
                if u is None:
                    print(f"erro: não há conta com o e-mail {args.email}", file=sys.stderr)
                    return 3
                senha, n = contas.redefinir_senha(c, u["id"])
                auditoria.registrar(c, acao="usuario.redefinir_senha", resultado="sucesso", canal="cli", ator_tipo="sistema",
                                    objeto_tipo="usuario", objeto_id=u["id"], detalhe={"sessoes_encerradas": n})
            print(f"senha provisória (exibida uma única vez): {senha}")
            if not u["ativo"]:
                print("atenção: a conta está desativada; reative-a em Administração → Usuários")
            return 0
        if args.cmd == "vincular-login-unico":
            return _vincular_login_unico(cfg, banco, args)
        if args.cmd == "confirmar-token":
            return _confirmar_token(banco, args)
        if args.cmd == "rotacionar-chave":
            return _rotacionar_chave(cfg, banco, args)
        if args.cmd == "copiar-objetos":
            import json

            from .armazenamento import ErroIntegridade, copiar_objetos

            if args.de == args.para:
                print("erro: origem e destino iguais", file=sys.stderr)
                return 2
            from .adaptadores.s3 import ErroS3

            ch = Chaveiro.carregar(cfg.arquivo_chaves)
            try:
                origem, destino = criar_destino(cfg, args.de), criar_destino(cfg, args.para)
                destino.verificar()
                r = copiar_objetos(banco, ch, origem, destino)
            except ErroIntegridade as e:
                print(f"erro: um objeto no destino não confere ({e}); nada foi apagado da origem", file=sys.stderr)
                return 2
            except (ErroS3, ValueError, OSError) as e:
                print(f"erro: {e}", file=sys.stderr)
                return 2
            with banco.conexao() as c:
                auditoria.registrar(c, acao="armazenamento.copiar", resultado="sucesso" if not r["ausentes"] else "falha", canal="cli",
                                    ator_tipo="sistema", detalhe={**r, "de": args.de, "para": args.para})
            print(json.dumps({**r, "de": origem.descrever(), "para": destino.descrever()}, ensure_ascii=False))
            if r["ausentes"]:
                print(f"atenção: {r['ausentes']} objeto(s) referenciado(s) no banco não existem na origem nem no destino", file=sys.stderr)
                return 3
            print(f"pronto: com AUTOSPDF_ARMAZENAMENTO={args.para} a plataforma passa a usar o destino; a origem ficou intacta")
            return 0
        if args.cmd == "mover-organizacao":
            import json

            from .armazenamento import DestinoIndisponivel, ErroIntegridade, mover_organizacao

            try:
                arm = Armazenamento.da_config(cfg, Chaveiro.carregar(cfg.arquivo_chaves))
            except ErroDestinos as e:
                print(f"erro: {e}", file=sys.stderr)
                return 2
            with banco.conexao() as c:
                org = c.execute("SELECT id, nome, destino FROM organizacoes WHERE id::text = %s OR lower(nome) = lower(%s)",
                                (args.organizacao, args.organizacao)).fetchone()
                if org is None:
                    print("erro: organização não encontrada", file=sys.stderr)
                    return 2
                para = args.para or org["destino"]
                if para not in arm.destinos:
                    print(f"erro: o destino {para} não está configurado neste servidor (AUTOSPDF_DESTINOS_ARQUIVO)", file=sys.stderr)
                    return 2
                if para != org["destino"]:   # os objetos novos já vão para lá enquanto os antigos viajam
                    c.execute("UPDATE organizacoes SET destino = %s WHERE id = %s", (para, org["id"]))
            try:
                r = mover_organizacao(banco, arm, org["id"], para, remover_origem=not args.manter_origem)
            except ErroIntegridade as e:
                print(f"erro: um objeto não confere no destino novo ({e}); ele continua apontando para a origem", file=sys.stderr)
                return 2
            except DestinoIndisponivel as e:
                print(f"erro: {e}", file=sys.stderr)
                return 2
            with banco.conexao() as c:
                auditoria.registrar(c, acao="armazenamento.mover_organizacao", resultado="sucesso" if not r["ausentes"] else "falha",
                                    canal="cli", ator_tipo="sistema", objeto_tipo="organizacao", objeto_id=org["id"],
                                    detalhe={**r, "de": org["destino"], "para": para})
            print(json.dumps({**r, "para": para}, ensure_ascii=False))
            if r["ausentes"]:
                print(f"atenção: {r['ausentes']} objeto(s) não estavam na origem; confira com uma cópia de segurança", file=sys.stderr)
                return 3
            return 0
        if args.cmd == "verificar-auditoria":
            with banco.conexao() as c:
                r = auditoria.verificar_cadeia(c)
            print(r)
            return 0 if r["integra"] else 2
        if args.cmd == "manutencao":
            import json
            from . import manutencao
            r = manutencao.executar(banco, Armazenamento.da_config(cfg, Chaveiro.carregar(cfg.arquivo_chaves)), cfg)
            print(json.dumps(r, ensure_ascii=False))
            return 0 if r["auditoria"]["estado"] != "recusada" else 2
        if args.cmd == "trabalhador":
            from .adaptadores.pdfcraft import PdfCraft
            from .adaptadores.stirling import Stirling
            import faulthandler

            from .trabalhos import Executor, esvaziar, iniciar_trabalhadores
            from .verificador import ClienteVerificador

            ch = Chaveiro.carregar(cfg.arquivo_chaves)
            arm = Armazenamento.da_config(cfg, ch)
            pc = PdfCraft(cfg.pdfcraft_cli, cfg.dir_temp / "pdfcraft", cfg.timeout_pdfcraft_s, cfg.memoria_pdfcraft_mb, tesseract=cfg.tesseract,
                          tessdata=cfg.tessdata, timeout_ocr_s=cfg.timeout_ocr_s, qpdf=cfg.qpdf, traco=cfg.traco) if cfg.pdfcraft_modo == "processo" else None
            vf = ClienteVerificador(cfg.url_verificador, cfg.extras.get("token_verificador", ""), cfg.timeout_pdfcraft_s + 30,
                                    timeout_ocr_s=cfg.timeout_ocr_s + 30) if cfg.pdfcraft_modo == "servico" else None
            banco.fechar()
            banco = db.Banco(cfg.url_banco, maximo=cfg.trabalhadores * 2 + 3)
            from . import manutencao, observabilidade, servidores
            no = servidores.No(banco, ch, arm, papel="trabalhador", servidor=cfg.servidor_nome, caminho_chaves=cfg.arquivo_chaves,
                               linhas=max(1, cfg.trabalhadores), sinal_s=cfg.sinal_s)
            rastreador = observabilidade.Rastreador.da_config(cfg, recurso={
                "service.instance.id": str(no.id), "autospdf.servidor": cfg.servidor_nome, "autospdf.papel": "trabalhador"})
            no.medidor = medidor = observabilidade.Medidor(rastreador)
            try:
                no.sinal()
            except Exception as e:  # sem banco na partida: o laço tenta de novo e, até lá, o nó não pega trabalho
                logging.getLogger("autospdf").warning("primeiro sinal sem banco: %s", e)
            execs = [Executor(banco, arm, Stirling(cfg.url_nucleo, cfg.timeout_nucleo_s), pc, cfg, verificador=vf, apto=lambda: no.apto,
                              rastreador=rastreador, medidor=medidor)
                     for _ in range(max(1, cfg.trabalhadores))]
            parar, threads = iniciar_trabalhadores(execs)
            sinal = servidores.iniciar(no, parar)
            exportador = rastreador.iniciar(parar) if rastreador.ligado else None
            manutencao.iniciar(banco, arm, cfg, parar)
            fim = threading.Event()
            signal.signal(signal.SIGTERM, lambda *_: fim.set())
            signal.signal(signal.SIGINT, lambda *_: fim.set())
            logging.getLogger("autospdf").info("trabalhador iniciado com %d linha(s)", len(execs))
            vida = Path(os.environ.get("AUTOSPDF_ARQUIVO_VIDA", str(cfg.dir_temp / "trabalhador.vivo")))
            vida.parent.mkdir(parents=True, exist_ok=True)
            while not fim.wait(15):  # sinal de vida para o healthcheck do contêiner
                # Uma chamada que não devolve o controle ao Python congela o processo inteiro, inclusive este laço: se ele não
                # voltar aqui em 5 minutos, o processo termina e o contêiner recomeça.
                faulthandler.dump_traceback_later(300, exit=True)
                if all(t.is_alive() for t in threads):
                    vida.touch()
                if any(x.estourado for x in execs):
                    faulthandler.dump_traceback_later(900, exit=True)   # esvaziar leva até 10 minutos
                    logging.getLogger("autospdf").error("trabalho preso além do prazo: o trabalhador vai reiniciar")
                    esvaziar(execs, threads, parar)
                    os._exit(1)
            faulthandler.cancel_dump_traceback_later()
            parar.set()
            for t in threads:
                t.join(timeout=30)
            sinal.join(timeout=10)
            if exportador is not None:
                exportador.join(timeout=15)
            return 0
    finally:
        banco.fechar()
    return 1


def _vincular_login_unico(cfg, banco, args) -> int:
    """Quem tem acesso ao servidor confere, no provedor, de quem é o identificador, e assume a ligação."""
    from . import auditoria, sso

    try:
        with banco.conexao() as c:
            u, nova = sso.vincular_pelo_operador(c, cfg, email=args.email, sujeito=args.identificador)
            if nova:
                auditoria.registrar(c, acao="usuario.ligar_identidade", resultado="sucesso", canal="cli", ator_tipo="sistema",
                                    objeto_tipo="usuario", objeto_id=u["id"],
                                    detalhe={"protocolo": "oidc", "senha_provisoria_descartada": False})
    except sso.ErroSSO as e:
        print(f"erro: {e}", file=sys.stderr)
        return 2 if e.codigo in ("sso_desativado", "identificador_invalido") else 3
    print(f"{'ligada' if nova else 'já estava ligada'}: a conta {args.email} entra pelo login único com esse identificador")
    if not u["ativo"]:
        print("atenção: a conta está desativada; reative-a em Administração → Usuários")
    return 0


def _confirmar_token(banco, args) -> int:
    """Quem tem acesso ao servidor confere, fora do sistema, de quem é o certificado, e assume a confirmação."""
    from . import auditoria, token_a3

    with banco.conexao() as c:
        r = c.execute("""SELECT t.*, u.nome AS conta FROM token_certificados t JOIN usuarios u ON u.id = t.titular_id
                          WHERE t.sha256 = %s AND u.email = %s AND t.removido_em IS NULL FOR UPDATE OF t""",
                      (args.certificado.strip().lower(), args.titular.strip().lower())).fetchone()
        if r is None or r["confirmado_em"] is not None:
            print("erro: " + ("esse certificado já está confirmado" if r else "não há cadastro pendente desse certificado para essa conta"),
                  file=sys.stderr)
            return 3
        token_a3.confirmar(c, r, por=None)
        auditoria.registrar(c, acao="token.confirmar", resultado="sucesso", canal="cli", ator_tipo="sistema", objeto_tipo="token_certificado",
                            objeto_id=r["id"], detalhe={"certificado_sha256": r["sha256"][:16], "titular_id": str(r["titular_id"])})
    print(f"confirmado: certificado de {r['titular']} (série {r['numero_serie']}) para a conta {r['conta']}")
    return 0


def _rotacionar_chave(cfg, banco, args) -> int:
    """Rotação da chave mestra (ADR 60). Fase 1: a chave nova entra no chaveiro sem uso. Fase 2, só quando todos os
    servidores vivos anunciam a mesma impressão dela: vira a primária do conjunto e as chaves de dados são
    re-embrulhadas. Sem outros servidores vivos, as duas fases acontecem de uma vez, como antes."""
    import time

    from . import auditoria, servidores
    from .armazenamento import Armazenamento, Chaveiro

    ch = Chaveiro.carregar(cfg.arquivo_chaves)
    if args.ativar:
        kid = args.ativar
        if kid not in ch.chaves:
            print(f"erro: a chave {kid} não está em {cfg.arquivo_chaves}", file=sys.stderr)
            return 2
    else:
        kid = ch.acrescentar(cfg.arquivo_chaves)
        print(f"chave nova {kid} acrescentada a {cfg.arquivo_chaves} (ainda sem uso)")
    alvo = servidores.impressao(ch.chaves[kid])
    prazo = time.monotonic() + max(0, args.esperar)
    while True:
        with banco.conexao() as c:
            todos = servidores.vivos(c, cfg.sinal_s * servidores.SEM_SINAL_VEZES)
        nos = [n for n in todos if servidores.apto(n)]     # os que estão fora do conjunto não servem nem gravam
        faltam = sorted({f"{n['servidor']} ({n['papel']})" for n in nos if (n["chaves"] or {}).get(kid) != alvo})
        if not faltam or time.monotonic() >= prazo:
            break
        time.sleep(2)
    if faltam:
        print("a chave nova ainda não está em todos os servidores vivos:")
        for f in faltam:
            print(f"  - {f}")
        print(f"copie {cfg.arquivo_chaves} para esses servidores (cada um relê o arquivo sozinho em até {cfg.sinal_s} s) e conclua com:")
        print(f"  autospdf rotacionar-chave --ativar {kid}")
        return 3
    fora = sorted({n["servidor"] for n in todos if not servidores.apto(n)})
    if fora:
        print(f"atenção: fora do conjunto, sem contar para a rotação: {', '.join(fora)} (veja Administração → Servidores)")
    ch.primaria = kid
    ch.salvar(cfg.arquivo_chaves)
    with banco.conexao() as c:
        servidores.definir_primaria_do_conjunto(c, kid)
        n = Armazenamento.da_config(cfg, ch).recifrar_deks(c)
        auditoria.registrar(c, acao="chaves.rotacionar", resultado="sucesso", canal="cli", ator_tipo="sistema",
                            detalhe={"kek": kid, "deks": n, "servidores": len({x["servidor"] for x in nos})})
    print(f"nova chave primária {kid}; {n} chaves de dados re-embrulhadas; {len(nos)} processo(s) vivo(s) já a tinham")
    return 0


if __name__ == "__main__":
    sys.exit(main())
