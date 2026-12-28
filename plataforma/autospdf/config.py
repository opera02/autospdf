"""Configuração por variáveis de ambiente (prefixo AUTOSPDF_). Segredos vêm de arquivos."""

from __future__ import annotations

import os
import re
import socket
from dataclasses import dataclass, field
from email.headerregistry import Address
from email.utils import parseaddr
from pathlib import Path
from urllib.parse import quote, urlencode


def _env(nome: str, padrao: str | None = None) -> str | None:
    valor = os.environ.get(f"AUTOSPDF_{nome}")
    return valor if valor not in (None, "") else padrao


def _segredo(nome: str) -> str | None:
    """Lê AUTOSPDF_<NOME>_ARQUIVO (preferido) ou AUTOSPDF_<NOME>."""
    arquivo = _env(f"{nome}_ARQUIVO")
    if arquivo:
        return Path(arquivo).read_text(encoding="utf-8").strip()
    return _env(nome)


def _arquivo_opcional(nome: str) -> str:
    """Caminho de AUTOSPDF_<NOME>; um arquivo vazio (segredo montado pelo compose sem conteúdo) conta como ausente.
    Caminho inexistente fica como está, para o erro aparecer no uso em vez de virar "desligado" em silêncio."""
    caminho = (_env(nome, "") or "").strip()
    if caminho and Path(caminho).is_file() and Path(caminho).stat().st_size == 0:
        return ""
    return caminho


def _bool(nome: str, padrao: bool) -> bool:
    v = _env(nome)
    return padrao if v is None else v.strip().lower() in ("1", "true", "sim", "yes", "on")


def _armazenamento() -> str:
    tipo = (_env("ARMAZENAMENTO", "local") or "local").strip().lower()
    if tipo not in ("local", "s3"):
        raise ValueError(f"AUTOSPDF_ARMAZENAMENTO inválido: {tipo} (use local ou s3)")
    return tipo


def _prefixo_s3(valor: str) -> str:
    valor = valor.strip().strip("/")
    return f"{valor}/" if valor else ""


def endereco_remetente(texto: str) -> Address | None:
    """AutosPDF <avisos@dominio>, ou só o endereço. None se não serve para um cabeçalho de e-mail."""
    nome, endereco = parseaddr(texto)
    if "\r" in texto or "\n" in texto or not re.fullmatch(r"[^@\s<>]+@[^@\s<>]+", endereco):
        return None
    try:
        return Address(display_name=nome or "AutosPDF", addr_spec=endereco)
    except Exception:
        return None


def _smtp() -> dict:
    """Servidor das notificações por e-mail (ADR 89). Sem AUTOSPDF_SMTP_SERVIDOR, nada é gerado nem enviado."""
    servidor = (_env("SMTP_SERVIDOR", "") or "").strip()
    if not servidor:
        return {}
    seguranca = (_env("SMTP_SEGURANCA", "starttls") or "").strip().lower()
    portas = {"starttls": 587, "tls": 465, "nenhuma": 25}
    if seguranca not in portas:
        raise ValueError(f"AUTOSPDF_SMTP_SEGURANCA inválida: {seguranca} (use starttls, tls ou nenhuma)")
    remetente, usuario = _env("SMTP_REMETENTE", "") or "", (_env("SMTP_USUARIO", "") or "").strip()
    if endereco_remetente(remetente) is None:
        raise ValueError("AUTOSPDF_SMTP_REMETENTE inválido: use algo como AutosPDF <avisos@seudominio.com.br>")
    senha = _segredo("SMTP_SENHA") or ""
    if usuario and seguranca == "nenhuma":
        raise ValueError("AUTOSPDF_SMTP_USUARIO exige conexão cifrada: com AUTOSPDF_SMTP_SEGURANCA=nenhuma a senha iria em claro")
    if usuario and not senha:
        raise ValueError("AUTOSPDF_SMTP_USUARIO está definido sem senha: preencha segredos/smtp_senha.txt")
    return dict(smtp_servidor=servidor, smtp_porta=int(_env("SMTP_PORTA", "") or portas[seguranca]), smtp_seguranca=seguranca, smtp_usuario=usuario,
                smtp_senha=senha, smtp_remetente=remetente, smtp_ca=_arquivo_opcional("SMTP_CA"))


@dataclass
class Config:
    url_banco: str
    dir_dados: Path
    arquivo_chaves: Path
    url_nucleo: str
    pdfcraft_modo: str  # "processo" | "servico" | "desligado"
    pdfcraft_cli: str
    url_verificador: str
    url_publica: str
    cookie_seguro: bool
    max_upload_mb: int                 # um pedido só: um proxy na frente pode ter limite próprio (ADR 79)
    timeout_nucleo_s: int
    timeout_pdfcraft_s: int
    memoria_pdfcraft_mb: int
    trabalhadores: int
    lease_s: int
    sessao_horas: int
    exigir_verificacao_link: bool
    dir_temp: Path                     # arquivos dos conversores, em claro: no Docker, memória do contêiner (tmpfs)
    dir_envios: Path | None = None     # envios e cópias grandes, sempre cifrados: precisa ser disco (None: dir_temp)
    memoria_documentos_mb: int = 400   # documentos inteiros na memória ao mesmo tempo, no processo que atende às pessoas (ADR 73)
    disco_temporario_mb: int = 4096    # envios e cópias temporárias ao mesmo tempo em dir_envios
    versao_pdfcraft: str = ""
    max_trabalhos_abertos: int = 300   # por pessoa: pendentes e em execução
    max_entradas_mb: float = 300       # soma dos arquivos de um trabalho (todos ficam na memória do trabalhador)
    max_arquivo_mb: int = 0            # um PDF inteiro, enviado em partes (ADR 79); 0 = o mesmo de max_upload_mb
    memoria_nucleo_mb: int = 0         # o que cada contêiner tem, para recusar antes o que não cabe (capacidade.py); 0 = não se sabe
    tmp_nucleo_mb: int = 0
    memoria_trabalhador_mb: int = 0
    memoria_verificador_mb: int = 0
    tmp_verificador_mb: int = 0
    nextcloud_url: str = ""           # vazio = integração desligada
    nextcloud_ca: str = ""            # arquivo de CA extra (opcional); o TLS é sempre verificado
    nextcloud_exportar: bool = True   # permite enviar cópias ao Nextcloud (com confirmação a cada envio)
    nextcloud_timeout_s: int = 60
    # Riscos recusados por padrão que a própria pessoa pode assumir a cada arquivo (ADR 67). False = nem com aceite.
    permitir_macro_office: bool = True
    permitir_javascript_pdf: bool = True
    tsa_url: str = ""                  # autoridade de carimbo de tempo RFC 3161 (vazio = carimbo desligado)
    # Página da web → PDF (ADR 70): o serviço coletor, único com saída para a internet; vazio = função desligada.
    url_coletor: str = ""
    # Conferência ICP-Brasil (SIG-07, ADR 84): o serviço que busca LCRs e raízes na internet; vazio = só com o que está guardado.
    url_icp: str = ""
    # Conferência de jurisprudência e leis (VER-01, ADR 92): o serviço que consulta as fontes oficiais; vazio = só com as tabelas do pacote.
    url_consultas: str = ""
    # Token A3 ligado ao servidor (SIG-06, ADR 65): o serviço assinador, numa rede interna; vazio = função desligada.
    url_assinador: str = ""
    timeout_assinador_s: int = 90      # inclui a espera na fila do token (uma assinatura de cada vez)
    retencao_resultados_dias: int = 30  # resultados de exportações e relatórios guardados; 0 = guarda sempre
    retencao_auditoria_dias: int = 0    # 0 = guarda toda a trilha; > 0 remove o que já foi exportado e passou do prazo
    tesseract: str = ""                 # programa do Tesseract usado pela revisão de OCR (vazio = procurar no PATH)
    tessdata: str = ""                  # pasta dos idiomas do Tesseract (vazio = a padrão do programa)
    timeout_ocr_s: int = 600            # leitura ou aplicação de uma revisão de OCR
    qpdf: str = ""                      # comprimir (ADR 93): abertura rápida e recompressão sem perda; vazio = sem essa opção
    traco: str = ""                     # idem, para preto e branco (plataforma/traco)
    # Google Drive e Microsoft (OneDrive e SharePoint): desligados enquanto o identificador do aplicativo OAuth estiver vazio.
    google_client_id: str = ""
    google_client_secret: str = ""      # segredo em arquivo (AUTOSPDF_GOOGLE_CLIENT_SECRET_ARQUIVO)
    google_exportar: bool = False       # enviar cópias ao Google Drive (com confirmação a cada envio)
    microsoft_client_id: str = ""
    microsoft_client_secret: str = ""   # segredo em arquivo (AUTOSPDF_MICROSOFT_CLIENT_SECRET_ARQUIVO)
    microsoft_locatario: str = "organizations"  # id do locatário do escritório (recomendado) ou organizations
    microsoft_exportar: bool = False
    microsoft_dominios: str = ""        # domínios extras dos links pré-autenticados (vírgulas); vazio = os padrões
    nuvem_timeout_s: int = 60
    # Assistente de IA (ADR 47): desligado por padrão. "local" é um modelo do escritório, numa rede privada, com API
    # compatível com a da OpenAI (Ollama, vLLM, llama.cpp); "anthropic" manda trechos de documentos para fora e só
    # funciona com ia_envio_externo, decisão da administração, além da confirmação da pessoa a cada pedido.
    ia_provedor: str = "desligado"      # desligado | local | anthropic
    ia_url: str = ""                    # local: endereço da API (ex.: http://ollama:11434/v1); precisa ser de rede privada
    ia_modelo: str = ""                 # local: nome do modelo (obrigatório); anthropic: vazio = claude-opus-5-5
    ia_chave: str = ""                  # segredo em arquivo (AUTOSPDF_IA_CHAVE_ARQUIVO); no modelo local é opcional
    ia_envio_externo: bool = False
    ia_timeout_s: int = 180
    ia_max_caracteres: int = 60000      # texto mandado de uma vez; acima disso a pessoa escolhe as páginas (nada é cortado)
    ia_max_resposta_bytes: int = 1024 * 1024  # corpo da resposta do modelo; acima disso a leitura para e o pedido falha
    ia_simultaneas: int = 2             # chamadas ao modelo ao mesmo tempo, no servidor todo
    # Login único (ADR 58): desligado por padrão. O provedor (Keycloak, Entra ID, Google Workspace, Authentik...) é do
    # escritório; a conta, o papel e as equipes continuam definidos no AutosPDF.
    oidc_emissor: str = ""              # issuer, ex.: https://sso.escritorio.com.br/realms/autospdf (https; http só na própria máquina)
    oidc_client_id: str = ""
    oidc_client_secret: str = ""        # segredo em arquivo (AUTOSPDF_OIDC_CLIENT_SECRET_ARQUIVO)
    oidc_nome: str = "login único"      # texto do botão: "Entrar com ..."
    oidc_escopos: str = "openid email profile"
    oidc_exigir_email_verificado: bool = True  # primeira ligação só com e-mail confirmado pelo provedor
    saml_idp_entidade: str = ""         # entityID do provedor SAML
    saml_idp_url: str = ""              # endereço de login do provedor (SingleSignOnService, HTTP-Redirect)
    saml_idp_cert: str = ""             # certificado de assinatura do provedor, PEM (AUTOSPDF_SAML_IDP_CERT_ARQUIVO)
    saml_sp_entidade: str = ""          # entityID do AutosPDF; vazio = {url_publica}/api/v1/sso/saml/metadados
    saml_sp_chave: str = ""             # chave PEM para assinar os pedidos de login (AUTOSPDF_SAML_SP_CHAVE_ARQUIVO; opcional)
    saml_sp_cert: str = ""              # certificado PEM dessa chave (AUTOSPDF_SAML_SP_CERT_ARQUIVO)
    saml_nome: str = "login único (SAML)"
    saml_email_confiavel: bool = False  # a administração confirma que o provedor não deixa a pessoa escolher o próprio e-mail
    saml_atributo_id: str = ""          # atributo que identifica a pessoa para sempre (matrícula, objectidentifier); vazio = NameID
    sso_criar_contas: bool = False      # cria a conta (papel usuário) no primeiro login; desligado = só contas já cadastradas
    sso_dominios: str = ""              # domínios de e-mail aceitos na primeira ligação (vírgulas); vazio = qualquer
    sso_exclusivo: bool = False         # com login único ligado, a senha só vale para administradores (acesso de emergência)
    sso_ca: str = ""                    # arquivo de CA extra para o TLS do provedor (o TLS é sempre verificado)
    sso_timeout_s: int = 20
    scim_ligado: bool = False           # /scim/v2 para o provedor criar e desativar contas e equipes (token gerado na administração)
    # Armazenamento dos objetos cifrados (ADR 59): "local" (volume de dados) ou "s3" (serviço compatível com S3).
    armazenamento: str = "local"
    s3_endpoint: str = ""            # vazio = AWS na região; senão https://servidor[:porta]
    s3_balde: str = ""
    s3_regiao: str = "us-east-1"
    s3_chave_acesso: str = ""
    s3_segredo: str = ""
    s3_estilo_caminho: str = "auto"  # auto | sim | nao
    s3_prefixo: str = "autospdf/"
    s3_enderecos_privados: bool = False
    s3_ca: str = ""
    s3_timeout_s: int = 60
    # Residência dos dados (ADR 63): destinos nomeados (disco ou S3 com região, balde e prefixo) que cada organização escolhe.
    destinos_arquivo: str = ""
    # Vários servidores em conjunto (ADR 60).
    servidor_nome: str = ""          # nome deste servidor no conjunto (vazio = nome da máquina)
    sinal_s: int = 15                # intervalo do sinal de vida no registro de nós
    # Rastreamento distribuído (ADR 61): desligado com o endpoint vazio. O coletor OTLP/HTTP precisa estar na rede interna
    # ou nesta máquina; endereço de fora só com otel_envio_externo (decisão da administração) e por https.
    otel_endpoint: str = ""          # ex.: http://jaeger:4318 ou http://otel-collector:4318 (recebe em /v1/traces)
    otel_amostra: float = 1.0        # fração dos rastros novos gravados (0 a 1)
    otel_envio_externo: bool = False
    otel_ca: str = ""                # CA extra para o https do coletor (o TLS é sempre verificado)
    otel_timeout_s: float = 10.0
    smtp_servidor: str = ""             # notificações por e-mail (ADR 89); vazio = desligadas
    smtp_porta: int = 587
    smtp_seguranca: str = "starttls"    # starttls | tls | nenhuma (só sem usuário e senha, num servidor da própria rede)
    smtp_usuario: str = ""
    smtp_senha: str = field(default="", repr=False)
    smtp_remetente: str = ""
    smtp_ca: str = ""                   # autoridade certificadora da rede do escritório, somada às públicas
    url_codigo_fonte: str = "https://github.com/opera02/autospdf"  # oferta do código a quem usa pela rede (AGPL-3.0, seção 13)
    extras: dict = field(default_factory=dict)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def max_arquivo_bytes(self) -> int:
        return max(self.max_upload_mb, self.max_arquivo_mb) * 1024 * 1024

    @property
    def max_resultado_bytes(self) -> int:
        """Teto do que uma operação pode devolver."""
        return max(4 * self.max_upload_bytes, 2 * self.max_arquivo_bytes)

    @property
    def max_soma_mb(self) -> float:
        """Soma das entradas de um trabalho: pelo menos um arquivo do maior tamanho aceito."""
        return max(self.max_entradas_mb, self.max_arquivo_mb)


_MODOS_TLS_BANCO = {"desligado": "", "exigir": "require", "verificar": "verify-full"}


def _url_banco() -> str:
    """URL do PostgreSQL. Com vários servidores (ADR 60) a conexão sai da máquina: AUTOSPDF_DB_TLS=verificar exige TLS
    e confere o certificado e o nome do banco contra a CA de AUTOSPDF_DB_CA; "exigir" cifra sem conferir (só para
    diagnóstico)."""
    url = _segredo("URL_BANCO")
    if not url:
        host = _env("DB_HOST", "localhost")
        porta = _env("DB_PORTA", "5432")
        nome = _env("DB_NOME", "autospdf")
        usuario = _env("DB_USUARIO", "autospdf")
        senha = _segredo("DB_SENHA") or ""
        url = f"postgresql://{quote(usuario, safe='')}:{quote(senha, safe='')}@{host}:{porta}/{nome}"
    modo = (_env("DB_TLS", "desligado") or "desligado").strip().lower()
    if modo not in _MODOS_TLS_BANCO:
        raise ValueError(f"AUTOSPDF_DB_TLS inválido: {modo} (use desligado, exigir ou verificar)")
    if not _MODOS_TLS_BANCO[modo]:
        return url
    params = {"sslmode": _MODOS_TLS_BANCO[modo]}
    if modo == "verificar":
        ca = _arquivo_opcional("DB_CA")
        if not ca:
            raise ValueError("AUTOSPDF_DB_TLS=verificar exige AUTOSPDF_DB_CA (certificado da autoridade que assinou o do banco)")
        params["sslrootcert"] = ca
    return url + ("&" if "?" in url else "?") + urlencode(params)


def endereco_codigo_fonte() -> str:
    """Endereço do código-fonte desta instalação. Quem altera a plataforma publica a própria versão e muda este valor."""
    url = (_env("URL_CODIGO_FONTE", "") or "https://github.com/opera02/autospdf").strip()
    if not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d{1,5})?(/[!-~]*)?", url):
        raise ValueError("AUTOSPDF_URL_CODIGO_FONTE inválido: use um endereço http(s) completo")
    return url


def _mb(nome: str) -> int:
    """Tamanho como o Docker escreve (1536m, 3g), em MB. Ausente ou ilegível: 0, não se sabe."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([bkmgt]?)b?", (_env(nome, "") or "").strip().lower())
    return int(float(m[1]) * {"": 1 / 1048576, "b": 1 / 1048576, "k": 1 / 1024, "m": 1, "g": 1024, "t": 1048576}[m[2]]) if m else 0


def carregar() -> Config:
    dir_dados = Path(_env("DIR_DADOS", "./dados"))
    return Config(
        url_banco=_url_banco(),
        dir_dados=dir_dados,
        arquivo_chaves=Path(_env("ARQUIVO_CHAVES", str(dir_dados / "chaves.json"))),
        url_nucleo=_env("URL_NUCLEO", "http://nucleo:8080").rstrip("/"),
        pdfcraft_modo=_env("PDFCRAFT_MODO", "processo"),
        pdfcraft_cli=_env("PDFCRAFT_CLI", "pdfcraft-cli"),
        url_verificador=_env("URL_VERIFICADOR", "http://verificador:8090").rstrip("/"),
        url_publica=_env("URL_PUBLICA", "http://localhost:8443").rstrip("/"),
        cookie_seguro=_bool("COOKIE_SEGURO", True),
        max_upload_mb=int(_env("MAX_UPLOAD_MB", "100")),
        max_arquivo_mb=max(0, int(_env("MAX_ARQUIVO_MB", "") or 0)),
        memoria_nucleo_mb=_mb("MEMORIA_NUCLEO"),
        tmp_nucleo_mb=_mb("TMP_NUCLEO"),
        memoria_trabalhador_mb=_mb("MEMORIA_TRABALHADOR"),
        memoria_verificador_mb=_mb("MEMORIA_VERIFICADOR"),
        tmp_verificador_mb=_mb("TMP_VERIFICADOR"),
        timeout_nucleo_s=int(_env("TIMEOUT_NUCLEO_S", "300")),
        timeout_pdfcraft_s=int(_env("TIMEOUT_PDFCRAFT_S", "60")),
        memoria_pdfcraft_mb=int(_env("MEMORIA_PDFCRAFT_MB", "1024")),
        trabalhadores=int(_env("TRABALHADORES", "2")),
        lease_s=int(_env("LEASE_S", "120")),
        max_trabalhos_abertos=max(1, int(_env("MAX_TRABALHOS_ABERTOS", "300"))),
        max_entradas_mb=max(1.0, float(_env("MAX_ENTRADAS_MB", "300"))),
        sessao_horas=int(_env("SESSAO_HORAS", "12")),
        exigir_verificacao_link=_bool("EXIGIR_VERIFICACAO_LINK", True),
        dir_temp=Path(_env("DIR_TEMP", str(dir_dados / "tmp"))),
        dir_envios=Path(_env("DIR_ENVIOS", "") or _env("DIR_TEMP", str(dir_dados / "tmp"))),
        memoria_documentos_mb=max(16, int(_env("MEMORIA_DOCUMENTOS_MB", "400"))),
        disco_temporario_mb=max(64, int(_env("DISCO_TEMPORARIO_MB", "4096"))),
        nextcloud_url=_env("NEXTCLOUD_URL", "").rstrip("/"),
        nextcloud_ca=_env("NEXTCLOUD_CA", ""),
        nextcloud_exportar=_bool("NEXTCLOUD_EXPORTAR", True),
        nextcloud_timeout_s=int(_env("NEXTCLOUD_TIMEOUT_S", "60")),
        permitir_macro_office=_bool("PERMITIR_MACRO_OFFICE", True),
        permitir_javascript_pdf=_bool("PERMITIR_JAVASCRIPT_PDF", True),
        tsa_url=_env("TSA_URL", "").strip(),
        url_coletor=(_env("URL_COLETOR", "") or "").strip().rstrip("/"),
        url_icp=(_env("URL_ICP", "") or "").strip().rstrip("/"),
        url_consultas=(_env("URL_CONSULTAS", "") or "").strip().rstrip("/"),
        url_assinador=(_env("URL_ASSINADOR", "") or "").strip().rstrip("/"),
        timeout_assinador_s=max(5, int(_env("TIMEOUT_ASSINADOR_S", "90"))),
        retencao_resultados_dias=max(0, int(_env("RETENCAO_RESULTADOS_DIAS", "30"))),
        retencao_auditoria_dias=max(0, int(_env("RETENCAO_AUDITORIA_DIAS", "0"))),
        tesseract=_env("TESSERACT", ""),
        tessdata=_env("TESSDATA", ""),
        timeout_ocr_s=max(30, int(_env("TIMEOUT_OCR_S", "600"))),
        qpdf=_env("QPDF", ""),
        traco=_env("TRACO", ""),
        google_client_id=_env("GOOGLE_CLIENT_ID", ""),
        google_client_secret=_segredo("GOOGLE_CLIENT_SECRET") or "",
        google_exportar=_bool("GOOGLE_EXPORTAR", False),
        microsoft_client_id=_env("MICROSOFT_CLIENT_ID", ""),
        microsoft_client_secret=_segredo("MICROSOFT_CLIENT_SECRET") or "",
        microsoft_locatario=_env("MICROSOFT_TENANT", "organizations"),
        microsoft_exportar=_bool("MICROSOFT_EXPORTAR", False),
        microsoft_dominios=_env("MICROSOFT_DOMINIOS", ""),
        nuvem_timeout_s=int(_env("NUVEM_TIMEOUT_S", "60")),
        ia_provedor=(_env("IA_PROVEDOR", "desligado") or "desligado").strip().lower(),
        ia_url=_env("IA_URL", "").rstrip("/"),
        ia_modelo=_env("IA_MODELO", ""),
        ia_chave=_segredo("IA_CHAVE") or "",
        ia_envio_externo=_bool("IA_ENVIO_EXTERNO", False),
        ia_timeout_s=max(10, int(_env("IA_TIMEOUT_S", "180"))),
        ia_max_caracteres=max(1000, int(_env("IA_MAX_CARACTERES", "60000"))),
        ia_max_resposta_bytes=min(16 * 1024 * 1024, max(64 * 1024, int(_env("IA_MAX_RESPOSTA_BYTES", str(1024 * 1024))))),
        ia_simultaneas=max(1, int(_env("IA_SIMULTANEAS", "2"))),
        oidc_emissor=(_env("OIDC_EMISSOR", "") or "").strip().rstrip("/"),
        oidc_client_id=_env("OIDC_CLIENT_ID", ""),
        oidc_client_secret=_segredo("OIDC_CLIENT_SECRET") or "",
        oidc_nome=_env("OIDC_NOME", "login único"),
        oidc_escopos=_env("OIDC_ESCOPOS", "openid email profile"),
        oidc_exigir_email_verificado=_bool("OIDC_EXIGIR_EMAIL_VERIFICADO", True),
        saml_idp_entidade=_env("SAML_IDP_ENTIDADE", ""),
        saml_idp_url=_env("SAML_IDP_URL", ""),
        saml_idp_cert=_segredo("SAML_IDP_CERT") or "",
        saml_sp_entidade=_env("SAML_SP_ENTIDADE", ""),
        saml_sp_chave=_segredo("SAML_SP_CHAVE") or "",
        saml_sp_cert=_segredo("SAML_SP_CERT") or "",
        saml_nome=_env("SAML_NOME", "login único (SAML)"),
        saml_email_confiavel=_bool("SAML_EMAIL_CONFIAVEL", False),
        saml_atributo_id=_env("SAML_ATRIBUTO_ID", "").strip(),
        sso_criar_contas=_bool("SSO_CRIAR_CONTAS", False),
        sso_dominios=_env("SSO_DOMINIOS", ""),
        sso_exclusivo=_bool("SSO_EXCLUSIVO", False),
        sso_ca=_arquivo_opcional("SSO_CA"),
        sso_timeout_s=max(5, int(_env("SSO_TIMEOUT_S", "20"))),
        scim_ligado=_bool("SCIM", False),
        servidor_nome=(_env("SERVIDOR_NOME", "") or socket.gethostname()).strip()[:80],
        sinal_s=max(2, int(_env("SINAL_S", "15"))),
        otel_endpoint=(_env("OTEL_ENDPOINT", "") or "").strip().rstrip("/"),
        otel_amostra=min(1.0, max(0.0, float(_env("OTEL_AMOSTRA", "1.0")))),
        otel_envio_externo=_bool("OTEL_ENVIO_EXTERNO", False),
        otel_ca=_arquivo_opcional("OTEL_CA"),
        otel_timeout_s=max(1.0, float(_env("OTEL_TIMEOUT_S", "10"))),
        armazenamento=_armazenamento(),
        s3_endpoint=(_env("S3_ENDPOINT", "") or "").strip().rstrip("/"),
        s3_balde=(_env("S3_BALDE", "") or "").strip(),
        s3_regiao=(_env("S3_REGIAO", "us-east-1") or "").strip(),
        s3_chave_acesso=(_segredo("S3_CHAVE_ACESSO") or "").strip(),
        s3_segredo=_segredo("S3_SEGREDO") or "",
        s3_estilo_caminho=(_env("S3_ESTILO_CAMINHO", "auto") or "auto").strip().lower(),
        s3_prefixo=_prefixo_s3(_env("S3_PREFIXO", "autospdf/") or ""),
        s3_enderecos_privados=_bool("S3_ENDERECOS_PRIVADOS", False),
        s3_ca=_arquivo_opcional("S3_CA"),
        s3_timeout_s=max(5, int(_env("S3_TIMEOUT_S", "60"))),
        destinos_arquivo=_arquivo_opcional("DESTINOS_ARQUIVO"),
        **_smtp(),
        url_codigo_fonte=endereco_codigo_fonte(),
        extras={
            "admin_email": _env("ADMIN_EMAIL"),
            "admin_senha": _segredo("ADMIN_SENHA"),
            "token_verificador": _segredo("VERIFICADOR_TOKEN") or "",
            "token_assinador": _segredo("ASSINADOR_TOKEN") or "",
            "token_coletor": _segredo("COLETOR_TOKEN") or "",
            "token_icp": _segredo("ICP_TOKEN") or "",
            "token_consultas": _segredo("CONSULTAS_TOKEN") or "",
        },
    )
