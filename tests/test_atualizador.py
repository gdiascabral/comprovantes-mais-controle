# -*- coding: utf-8 -*-
"""
Testes do script que troca o executável.

A troca só acontece quando entra biblioteca nova — raro, e portanto pouco
exercitado. Dois defeitos ficaram escondidos até a v1.0.60: restos de `_MEI`
quebrando a extração seguinte (o erro que apareceu de verdade) e o `start`
rodando mesmo com a troca falhada.
"""
import io
import shutil
import sys
import zipfile
from pathlib import Path

import pytest

import atualizador

NOVO = Path(r"C:\Temp\novo.exe")
EXE = Path(r"C:\App\Comprovantes.exe")


def script() -> str:
    return atualizador.script_de_troca(1234, NOVO, EXE)


def test_espera_o_processo_morrer_antes_de_mexer():
    s = script()
    assert 'tasklist /FI "PID eq 1234"' in s
    # a espera vem ANTES do move, senão trocaria o exe em uso
    assert s.index("goto espera") < s.index("move /y")


def test_usa_expansao_atrasada_no_contador():
    """Ler `%tent%` no mesmo bloco em que o `set /a` escreve dá o valor da
    volta anterior — o retry contava errado (31 tentativas em vez de 30)."""
    s = script()
    assert "setlocal enabledelayedexpansion" in s
    assert "!tent! LSS 30" in s
    assert "%tent%" not in s


def test_o_retry_nao_fica_preso_em_bloco():
    # O `if` de parada em linha própria, fora de `( ... )`, para o contador
    # valer o que aparenta valer.
    linha = next(l for l in script().splitlines() if "LSS 30" in l)
    assert linha.strip().startswith("if !tent!")


def test_so_abre_o_app_se_a_troca_deu_certo():
    s = script()
    assert "if not errorlevel 1 goto trocou" in s
    # o start está depois do rótulo :trocou, e há uma saída de erro antes dele
    assert s.index(":trocou") < s.index('start ""')
    assert s.index("exit /b 1") < s.index(":trocou")


def test_falha_explica_o_que_fazer_e_nao_abre_nada():
    s = script()
    trecho = s[s.index("Nao consegui substituir"):s.index(":trocou")]
    assert "pause" in trecho and "exit /b 1" in trecho
    assert "start" not in trecho


def test_limpa_os_MEI_antes_de_abrir():
    """Resto de extração anterior derruba o exe onefile com 'Failed to load
    Python DLL' — foi o erro real da troca da v1.0.60."""
    s = script()
    assert "_MEI*" in s and "rd /s /q" in s
    assert s.index("_MEI*") < s.index('start ""')


def test_caminhos_vao_entre_aspas():
    # "C:\Arquivos Morais\..." e "Program Files" têm espaço no nome.
    s = script()
    assert f'"{NOVO}"' in s and f'"{EXE}"' in s


def test_o_bat_se_apaga_no_fim():
    assert script().rstrip().endswith('del "%~f0"')


# ------------------------------------------------------- extração do codigo.zip
# O codigo.zip chega pela rede e vira código executado na máquina de quem usa:
# é o caminho mais curto que existe para plantar arquivo fora da pasta do app.

def _zip_com(tmp_path: Path, nomes: list[str]) -> Path:
    z = tmp_path / "codigo.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for n in nomes:
            zf.writestr(n, "print('oi')\n")
    return z


def test_extrai_zip_normal(tmp_path):
    z = _zip_com(tmp_path, ["comprovantes_app.py", "anexar/config.py"])
    destino = tmp_path / "codigo_nova"
    atualizador._extrair_seguro(z, destino)
    assert (destino / "comprovantes_app.py").is_file()
    assert (destino / "anexar" / "config.py").is_file()


def test_recusa_caminho_que_sobe_de_pasta(tmp_path):
    """zip-slip: `extractall` obedeceria "../" e escreveria fora do destino."""
    z = _zip_com(tmp_path, ["../plantado.py"])
    destino = tmp_path / "codigo_nova"
    with pytest.raises(RuntimeError, match="caminho suspeito"):
        atualizador._extrair_seguro(z, destino)
    assert not (tmp_path / "plantado.py").exists()


def test_recusa_caminho_absoluto(tmp_path):
    z = _zip_com(tmp_path, ["C:/Windows/Temp/plantado.py"])
    destino = tmp_path / "codigo_nova"
    with pytest.raises(RuntimeError, match="caminho suspeito"):
        atualizador._extrair_seguro(z, destino)


# ------------------------------------------------------- codificação do .bat
# 11/08/2026: a troca falhou na máquina real com
#   "O Windows não pode encontrar 'C:\AUTOMA├ç├òES MAIS CONTROLE\...'"
# O .bat era gravado em UTF-8 e o cmd.exe lê .bat na codepage OEM (850 aqui):
# "Ç" e "Õ" viravam "├ç" e "├ò". O app entrava em laço — abria, baixava 152 MB,
# falhava, fechava.

def test_o_bat_nao_estraga_caminho_com_acento(tmp_path):
    """Com acento no caminho, o conteúdo tem de sobreviver à codepage do cmd.

    Ou o caminho sai em 8.3 (ASCII puro), ou ele precisa ao menos ser
    gravável na codepage OEM sem virar outra coisa."""
    pasta = tmp_path / "AUTOMAÇÕES MAIS CONTROLE"
    pasta.mkdir()
    exe = pasta / "App.exe"
    exe.write_bytes(b"x")
    novo = tmp_path / "App novo.exe"
    novo.write_bytes(b"y")

    s = atualizador.script_de_troca(1234, novo, exe)
    cp = atualizador._codepage_do_cmd()
    # O teste de verdade: gravar como o app grava e reler como o cmd lê.
    de_volta = s.encode(cp, errors="strict").decode(cp)
    assert de_volta == s, "o .bat não sobrevive à ida e volta pela codepage do cmd"
    assert "├" not in de_volta


def test_codepage_do_cmd_nunca_e_utf8():
    """Se um dia isto devolver utf-8, o bug de 11/08/2026 volta inteiro."""
    cp = atualizador._codepage_do_cmd()
    assert cp.startswith("cp")
    assert cp not in ("cp65001", "utf-8", "utf8")


def test_caminho_curto_e_ascii_quando_existe(tmp_path):
    pasta = tmp_path / "PASTA COM ACENTO ÇÕ"
    pasta.mkdir()
    alvo = pasta / "arquivo.exe"
    alvo.write_bytes(b"x")
    curto = atualizador._caminho_curto(alvo)
    if curto:                       # 8.3 pode estar desligado no volume
        assert all(ord(c) < 128 for c in curto), curto


def test_caminho_curto_de_arquivo_inexistente_devolve_vazio(tmp_path):
    """Sem o arquivo, o Windows não tem 8.3 para dar — e aí vale o caminho
    longo, gravado na codepage do cmd."""
    assert atualizador._caminho_curto(tmp_path / "nao-existe.exe") == ""


# ------------------------------------------------ o nome longo do exe (14/08/2026)
# O 8.3 é ENDEREÇO, nunca NOME. Ele entrou (com razão) para o caminho não ter
# acento; o defeito foi usá-lo também como ALVO do `move`. Medido: `move /y
# origem "…\COMPRO~1.EXE"` deixa na pasta um arquivo chamado literalmente
# COMPRO~1.EXE, porque o `/y` APAGA o destino antes de renomear a origem — e,
# apagado o arquivo, o apelido 8.3 deixa de ser apelido de coisa nenhuma.
# Aconteceu duas vezes na máquina real e quebrou o atalho da área de trabalho.

def _linha(s: str, comeco: str) -> str:
    return next(l for l in s.splitlines() if l.startswith(comeco))


def test_a_troca_devolve_o_nome_longo_do_exe():
    s = script()
    ren = _linha(s, "ren ")
    # O `ren` recebe NOME, não caminho — é por isso que ele serve aqui: o
    # acento mora na PASTA, e a pasta não passa pelo segundo argumento.
    de, para = ren.split('"')[1], ren.split('"')[3]
    assert para == EXE.name
    assert "\\" not in para and "/" not in para
    assert de.endswith(".exe")
    # e ele vem DEPOIS do move ter dado certo: com o move falhado não há o que
    # renomear, e renomear o exe velho seria estragar o que ainda funciona.
    assert s.index("move /y") < s.index("\nren ")
    assert s.index(":trocou") < s.index("\nren ")


def test_o_app_reabre_pelo_nome_longo():
    """O atalho da área de trabalho aponta para o nome longo: reabrir pelo 8.3
    esconderia que o nome se perdeu — o app subiria e o atalho, não."""
    s = script()
    start = _linha(s, 'start ""')
    assert start.endswith(f'{EXE.name}"')
    assert s.index("\nren ") < s.index('start ""')


def test_com_8_3_o_move_mira_o_curto_e_o_ren_devolve_o_longo(tmp_path):
    """Os dois ao mesmo tempo, que é o ponto: caminho curto para chegar à
    pasta (imune à codepage) e nome longo de volta no fim."""
    pasta = tmp_path / "AUTOMAÇÕES MAIS CONTROLE"
    pasta.mkdir()
    exe = pasta / "Comprovantes Mais Controle.exe"
    exe.write_bytes(b"x")
    novo = tmp_path / "Comprovantes Mais Controle novo.exe"
    novo.write_bytes(b"y")

    curto = atualizador._caminho_curto(exe)
    if not curto:
        pytest.skip("8.3 desligado neste volume")
    s = atualizador.script_de_troca(1234, novo, exe)

    move = _linha(s, "move /y")
    assert exe.name not in move, "o nome longo não pode ser alvo do move"
    assert f'ren "{curto}" "{exe.name}"' in s
    assert f'start "" "{Path(curto).parent / exe.name}"' in s


# ------------------------------------------------------------ travar_versao.txt
# O freio de mão de quem NÃO é programador. Release ruim chega sozinha a todo
# mundo no próximo abrir, e até aqui a única saída era esperar a correção.

def test_sem_arquivo_nao_ha_trava(tmp_path):
    assert atualizador._tag_travada(tmp_path) == ""


def test_a_trava_e_a_tag_escrita(tmp_path):
    (tmp_path / "travar_versao.txt").write_text("v1.0.75\n", encoding="utf-8")
    assert atualizador._tag_travada(tmp_path) == "v1.0.75"


def test_a_trava_ignora_branco_e_comentario(tmp_path):
    """Quem edita no Bloco de Notas deixa linha em branco, e comentar a trava
    é mais natural do que apagá-la."""
    (tmp_path / "travar_versao.txt").write_text(
        "# preso ate a v1.0.78 ser corrigida\n\nv1.0.75\n", encoding="utf-8")
    assert atualizador._tag_travada(tmp_path) == "v1.0.75"


def test_trava_ilegivel_e_o_mesmo_que_nao_travar(tmp_path, monkeypatch):
    """Melhor seguir atualizando do que travar numa versão que não existe."""
    monkeypatch.setattr(atualizador, "_logar", lambda *_: None)
    (tmp_path / "travar_versao.txt").write_text("a ultima que prestava\n",
                                                encoding="utf-8")
    assert atualizador._tag_travada(tmp_path) == ""


# --------------------------------------------- instalação do codigo.zip
# O pacote que roda em TODA abertura era o único sem conferência de tamanho —
# o download do exe, que é raro, já tinha a dele. E a pasta anterior era
# apagada logo depois da troca, o que deixava a atualização sem volta.

class _Resposta:
    def __init__(self, corpo=None, conteudo=b"", cabecalhos=None):
        self._corpo = corpo or {}
        self.content = conteudo
        self.headers = cabecalhos or {}
        self.status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return self._corpo

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class _RequestsFalso:
    """Só o que `_atualizar_codigo` usa: a API da release e o zip."""

    def __init__(self, tag, corpo_zip, cabecalhos=None):
        self.tag = tag
        self.corpo_zip = corpo_zip
        self.cabecalhos = cabecalhos
        self.urls = []

    def get(self, url, **_):
        self.urls.append(url)
        if url.startswith("https://api.github.com"):
            return _Resposta({"tag_name": self.tag})
        cab = self.cabecalhos
        if cab is None:
            cab = {"content-length": str(len(self.corpo_zip))}
        return _Resposta(conteudo=self.corpo_zip, cabecalhos=cab)


def _codigo_zip(tag: str, minimo: str = "") -> bytes:
    """O codigo.zip daquela release. Com `minimo`, ele leva o
    `motor_minimo.txt` junto — que é o arquivo por onde o código exige motor
    novo, e sem o qual não há como encenar o incidente de 03/09/2026."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("comprovantes_app.py", "def main():\n    pass\n")
        zf.writestr("versao.txt", tag + "\n")
        if minimo:
            zf.writestr("motor_minimo.txt", minimo + "\n")
    return buf.getvalue()


def _instalado(tmp_path, versao="v1.0.77"):
    """Uma pasta `codigo` já instalada + a cópia de fábrica, como no exe."""
    pasta = tmp_path / "codigo"
    pasta.mkdir()
    (pasta / "comprovantes_app.py").write_text("velho\n", encoding="utf-8")
    (pasta / "versao.txt").write_text(versao + "\n", encoding="utf-8")
    emb = tmp_path / "codigo_embutido"
    emb.mkdir()
    (emb / "versao.txt").write_text("v1.0.70\n", encoding="utf-8")
    return pasta, emb


def _fingir_rede(monkeypatch, falso):
    monkeypatch.setattr(atualizador, "_logar", lambda *_: None)
    monkeypatch.setitem(sys.modules, "requests", falso)
    return falso


def test_a_pasta_anterior_fica_guardada(tmp_path, monkeypatch):
    """São ~370 KB — menos que um comprovante em PDF — pelo direito de voltar
    sem depender de rede: renomear `codigo_velha` para `codigo` desfaz."""
    pasta, emb = _instalado(tmp_path)
    _fingir_rede(monkeypatch, _RequestsFalso("v1.0.78", _codigo_zip("v1.0.78")))
    atualizador._atualizar_codigo(pasta, emb)
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v1.0.78"
    velha = tmp_path / "codigo_velha"
    assert (velha / "versao.txt").read_text(encoding="utf-8").strip() == "v1.0.77"


def test_zip_truncado_e_recusado_e_nao_derruba_o_que_ja_havia(tmp_path,
                                                              monkeypatch):
    """Sem esta conferência, o `extractall` grava "até onde deu": o app abria
    com metade dos arquivos de ontem e metade dos de hoje."""
    pasta, emb = _instalado(tmp_path)
    _fingir_rede(monkeypatch, _RequestsFalso(
        "v1.0.78", _codigo_zip("v1.0.78"),
        cabecalhos={"content-length": "999999"}))
    with pytest.raises(RuntimeError, match="incompleto"):
        atualizador._atualizar_codigo(pasta, emb)
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v1.0.77"


def test_resposta_que_nao_e_zip_diz_o_que_houve(tmp_path, monkeypatch):
    """A causa provável não é adulteração: é portal de wi-fi respondendo 200
    com HTML. "File is not a zip file" no log não diria isso a ninguém."""
    pasta, emb = _instalado(tmp_path)
    _fingir_rede(monkeypatch, _RequestsFalso(
        "v1.0.78", b"<html>entre com seu e-mail para navegar</html>"))
    with pytest.raises(RuntimeError, match="não é um zip válido"):
        atualizador._atualizar_codigo(pasta, emb)
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v1.0.77"


def test_travado_busca_a_tag_e_aceita_ir_para_TRAS(tmp_path, monkeypatch):
    """Voltar é o motivo de a trava existir: "só o que for mais novo" aqui
    seria a mesma coisa que não ter trava."""
    pasta, emb = _instalado(tmp_path, "v1.0.78")
    (tmp_path / "travar_versao.txt").write_text("v1.0.75\n", encoding="utf-8")
    falso = _fingir_rede(monkeypatch,
                         _RequestsFalso("v1.0.75", _codigo_zip("v1.0.75")))
    atualizador._atualizar_codigo(pasta, emb)
    assert "releases/tags/v1.0.75" in falso.urls[0]
    assert "/releases/download/v1.0.75/codigo.zip" in falso.urls[1]
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v1.0.75"


def test_travado_no_que_ja_esta_instalado_nao_rebaixa_nada(tmp_path, monkeypatch):
    pasta, emb = _instalado(tmp_path, "v1.0.75")
    (tmp_path / "travar_versao.txt").write_text("v1.0.75\n", encoding="utf-8")
    falso = _fingir_rede(monkeypatch,
                         _RequestsFalso("v1.0.75", _codigo_zip("v1.0.75")))
    atualizador._atualizar_codigo(pasta, emb)
    assert len(falso.urls) == 1, "baixou de novo o que já estava instalado"


def test_sem_trava_o_app_nunca_volta_sozinho(tmp_path, monkeypatch):
    """Release podada (o CI mantém 4) pode fazer a `latest` ficar mais VELHA
    que a instalada. Sem trava, isso não desfaz atualização nenhuma."""
    pasta, emb = _instalado(tmp_path, "v1.0.78")
    falso = _fingir_rede(monkeypatch,
                         _RequestsFalso("v1.0.75", _codigo_zip("v1.0.75")))
    atualizador._atualizar_codigo(pasta, emb)
    assert len(falso.urls) == 1
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v1.0.78"


def _fingir_exe(tmp_path, monkeypatch, v_codigo, v_embutida, travar=None):
    exe_dir = tmp_path / "app"
    (exe_dir / "codigo").mkdir(parents=True)
    (exe_dir / "codigo" / "versao.txt").write_text(v_codigo + "\n",
                                                   encoding="utf-8")
    emb = tmp_path / "mei" / "codigo_embutido"
    emb.mkdir(parents=True)
    (emb / "versao.txt").write_text(v_embutida + "\n", encoding="utf-8")
    if travar:
        (exe_dir / "travar_versao.txt").write_text(travar + "\n",
                                                   encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(exe_dir / "app.exe"))
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "mei"), raising=False)
    monkeypatch.setattr(atualizador, "_atualizar_codigo", lambda *_: None)
    monkeypatch.setattr(atualizador, "_logar", lambda *_: None)
    return exe_dir / "codigo", emb


def test_a_trava_vence_a_copia_de_fabrica(tmp_path, monkeypatch):
    """O caso que interessa: quem trava está voltando de uma release ruim, e o
    exe que a trouxe traz o código ruim EMBUTIDO. A regra ">= embutida"
    desfaria a trava em silêncio — o pior desfecho para um freio de mão."""
    pasta, _ = _fingir_exe(tmp_path, monkeypatch, "v1.0.75", "v1.0.78",
                           travar="v1.0.75")
    assert atualizador.preparar_codigo() == pasta


def test_sem_trava_a_copia_de_fabrica_vence_o_codigo_mais_velho(tmp_path,
                                                                monkeypatch):
    """O contraexemplo que mostra que a regra normal continua de pé."""
    _, emb = _fingir_exe(tmp_path, monkeypatch, "v1.0.75", "v1.0.78")
    assert atualizador.preparar_codigo() == emb


# ------------------------------------------------- o portão das releases
# Desde 09/2026 a build publica PRÉVIA (`prerelease: true`) e só o workflow
# `.github/workflows/liberar.yml` a torna a versão de todo mundo. Nada disso
# está escrito aqui: quem separa prévia de liberada é a PRÓPRIA API do GitHub,
# porque `/releases/latest` devolve, por definição, a release mais nova que
# NÃO é prerelease nem draft.
#
# É uma dependência silenciosa — o atualizador não fala em `prerelease` em
# lugar nenhum —, e trocar `/releases/latest` pela LISTA `/releases` (que é o
# endereço óbvio para quem quiser "ver as releases") abriria o portão de volta
# sem quebrar nada visível: a prévia da última build entraria em toda máquina
# na abertura seguinte. Estes testes existem para isso doer aqui.

class _Erro404(Exception):
    """O que o `requests` levanta no `raise_for_status` de uma 404."""


class _RespostaGitHub(_Resposta):
    def __init__(self, corpo=None, conteudo=b"", cabecalhos=None, status=200):
        super().__init__(corpo, conteudo, cabecalhos)
        self._corpo = corpo if corpo is not None else {}
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise _Erro404(f"{self.status_code} Client Error")


def _release(tag, previa=False, rascunho=False, com_exe=True):
    """Uma release como a API a devolve.

    O exe se chama "Comprovantes.Mais.Controle.exe", com PONTOS: o build.yml
    sobe "Comprovantes Mais Controle.exe" e o GitHub troca os espaços do nome
    do asset. Quem o procurasse pelo nome não o acharia — `_url_do_exe`
    procura pela EXTENSÃO, e é por isso que ele funciona.

    `com_exe=False` é a release incompleta: a build publicou o `codigo.zip` e
    morreu antes do executável. Acontece, e o que o atualizador faz nela é
    parte do desenho (não trocar nada)."""
    base = f"https://github.com/{atualizador.REPO}/releases/download/{tag}"
    assets = [{"name": "codigo.zip",
               "browser_download_url": f"{base}/codigo.zip"}]
    if com_exe:
        assets.append(
            {"name": "Comprovantes.Mais.Controle.exe",
             "browser_download_url": f"{base}/Comprovantes.Mais.Controle.exe"})
    return {
        "tag_name": tag,
        "prerelease": previa,
        "draft": rascunho,
        "assets": assets,
    }


class _GitHubFalso:
    """A API de releases do GitHub, com a semântica que o portão usa.

    Não é um dublê que devolve sempre a mesma coisa: ele guarda a lista de
    releases e responde a cada endereço como o GitHub responde. É o que faz o
    teste medir a ESCOLHA do atualizador, e não a resposta que o teste
    preparou:

    - `/releases/latest` → a mais nova que não é prévia nem rascunho, e 404
      quando não há nenhuma liberada;
    - `/releases` (a lista) → tudo, prévia inclusive, na ordem em que veio;
    - `/releases/tags/<tag>` → aquela tag, seja ela prévia ou não. É por aqui
      que o `travar_versao.txt` passa, e é de propósito.
    """

    def __init__(self, releases, minimos=None):
        self.releases = list(releases)      # da mais nova para a mais velha
        # tag → o `motor_minimo.txt` que o codigo.zip DAQUELA release carrega.
        self.minimos = dict(minimos or {})
        self.urls = []

    def _liberadas(self):
        return [r for r in self.releases
                if not r["prerelease"] and not r["draft"]]

    def get(self, url, **_):
        self.urls.append(url)
        if url.endswith("/releases/latest"):
            liberadas = self._liberadas()
            if not liberadas:
                return _RespostaGitHub(status=404)
            return _RespostaGitHub(liberadas[0])
        if "/releases/tags/" in url:
            tag = url.rsplit("/", 1)[-1]
            for r in self.releases:
                if r["tag_name"] == tag:
                    return _RespostaGitHub(r)
            return _RespostaGitHub(status=404)
        if url.endswith("/releases"):
            return _RespostaGitHub(self.releases)
        # Download de asset: o corpo é coerente com a tag que está no endereço,
        # senão o teste não saberia dizer QUAL release foi instalada.
        tag = url.split("/releases/download/")[1].split("/")[0]
        corpo = _codigo_zip(tag, self.minimos.get(tag, ""))
        return _RespostaGitHub(
            conteudo=corpo, cabecalhos={"content-length": str(len(corpo))})


# A prévia é a mais nova e a liberada é a anterior: é o estado do repositório
# entre um push e a decisão de liberar, que agora é o estado normal dele.
_COM_PREVIA_NO_TOPO = [
    _release("v1.0.79", previa=True),
    _release("v1.0.78"),
    _release("v1.0.77"),
]


def test_o_endereco_perguntado_e_o_que_ignora_previa(tmp_path, monkeypatch):
    """A dependência inteira do portão cabe nesta linha do atualizador.

    Trocando `/releases/latest` por `/releases`, o teste seguinte também cai —
    mas este cai ANTES, e dizendo o que foi trocado."""
    assert atualizador.API_LATEST.endswith("/releases/latest")

    pasta, emb = _instalado(tmp_path)
    falso = _fingir_rede(monkeypatch, _GitHubFalso(_COM_PREVIA_NO_TOPO))
    atualizador._atualizar_codigo(pasta, emb)
    assert falso.urls[0] == atualizador.API_LATEST


def test_a_previa_nao_chega_ao_usuario(tmp_path, monkeypatch):
    """O ponto do portão: a build de hoje existe, e o app não a instala.

    Instalada a v1.0.77, prévia v1.0.79 no topo, liberada v1.0.78 logo abaixo
    — quem entra é a v1.0.78."""
    pasta, emb = _instalado(tmp_path)
    falso = _fingir_rede(monkeypatch, _GitHubFalso(_COM_PREVIA_NO_TOPO))
    atualizador._atualizar_codigo(pasta, emb)
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v1.0.78"
    assert not any("v1.0.79" in u for u in falso.urls), \
        "baixou a prévia: o portão está aberto"


def test_a_lista_de_releases_traria_a_previa_e_por_isso_nao_serve():
    """O contraexemplo que dá sentido ao teste acima.

    Não exercita o atualizador: documenta a diferença entre os dois endereços,
    que é a razão de um não poder ser trocado pelo outro."""
    falso = _GitHubFalso(_COM_PREVIA_NO_TOPO)
    lista = falso.get(f"https://api.github.com/repos/{atualizador.REPO}/releases")
    assert lista.json()[0]["tag_name"] == "v1.0.79"     # a prévia vem primeiro
    assert falso.get(atualizador.API_LATEST).json()["tag_name"] == "v1.0.78"


def test_rascunho_tambem_fica_de_fora(tmp_path, monkeypatch):
    """Rascunho anda junto com prévia porque a API os ignora pelo mesmo motivo
    — e a poda do build.yml trata os dois como uma categoria só."""
    pasta, emb = _instalado(tmp_path)
    _fingir_rede(monkeypatch, _GitHubFalso([
        _release("v1.0.80", rascunho=True),
        _release("v1.0.79", previa=True),
        _release("v1.0.78"),
    ]))
    atualizador._atualizar_codigo(pasta, emb)
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v1.0.78"


def test_o_exe_completo_tambem_so_vem_de_release_liberada(monkeypatch):
    """O outro ponto em que o atualizador escolhe uma release. Ele é raro (só
    quando entra biblioteca nova), e é justamente por isso que passaria
    despercebido: portão que segura o codigo.zip e deixa passar 150 MB de
    prévia não é portão nenhum."""
    _fingir_rede(monkeypatch, _GitHubFalso(_COM_PREVIA_NO_TOPO))
    url, nome = atualizador._url_do_exe()
    assert "/v1.0.78/" in url and "v1.0.79" not in url
    assert nome.lower().endswith(".exe")


def test_sem_nenhuma_liberada_o_app_abre_com_o_que_tem(tmp_path, monkeypatch):
    """Nada liberado ainda — o estado logo depois de ligar o portão. Não há o
    que atualizar, e "não há o que atualizar" não pode virar erro na cara de
    quem só quer abrir o programa: a 404 do `/releases/latest` é engolida e
    registrada pelo `preparar_codigo`, como toda falha de rede."""
    exe_dir = tmp_path / "app"
    pasta = exe_dir / "codigo"
    pasta.mkdir(parents=True)
    (pasta / "versao.txt").write_text("v1.0.77\n", encoding="utf-8")
    (pasta / "comprovantes_app.py").write_text("velho\n", encoding="utf-8")
    emb = tmp_path / "mei" / "codigo_embutido"
    emb.mkdir(parents=True)
    (emb / "versao.txt").write_text("v1.0.70\n", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(exe_dir / "app.exe"))
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "mei"), raising=False)

    registro = []
    monkeypatch.setattr(atualizador, "_logar", registro.append)
    falso = _GitHubFalso([_release("v1.0.79", previa=True),
                          _release("v1.0.78", previa=True)])
    monkeypatch.setitem(sys.modules, "requests", falso)

    assert atualizador.preparar_codigo() == pasta
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v1.0.77"
    # Uma pergunta ao `latest` por dono (10/12/2026): o 404 de "nada liberado"
    # é igual ao de "repositório não está aqui", então o segundo dono também é
    # consultado. O que este teste protege é que nada seja BAIXADO.
    assert falso.urls == [atualizador._LATEST.format(repo=r)
                          for r in atualizador.REPOS], \
        "baixou alguma coisa sem haver release liberada"
    assert any("404" in m for m in registro), registro


def test_a_trava_enxerga_previa_e_e_assim_que_se_testa_antes_de_liberar(
        tmp_path, monkeypatch):
    """A porta de serviço do portão, e ela é deliberada.

    `travar_versao.txt` busca a release pela TAG (`/releases/tags/…`), que
    responde por prévia também. É o que permite pôr a prévia numa máquina só,
    conferir, e só então liberá-la para as outras — sem isso, o único jeito de
    experimentar uma versão seria entregá-la a todo mundo. Continua exigindo
    criar um arquivo ao lado do exe: ninguém cai nisto sem querer."""
    pasta, emb = _instalado(tmp_path, "v1.0.78")
    (tmp_path / "travar_versao.txt").write_text("v1.0.79\n", encoding="utf-8")
    falso = _fingir_rede(monkeypatch, _GitHubFalso(_COM_PREVIA_NO_TOPO))
    atualizador._atualizar_codigo(pasta, emb)
    assert "releases/tags/v1.0.79" in falso.urls[0]
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v1.0.79"


# ------------------------------ o motor vem da MESMA release do código (03/09)
# O portão criou um estado que antes não existia: o código pode vir de uma
# release que NÃO é a `latest`. Enquanto latest era sempre a mais nova, buscar
# o codigo.zip numa release e o exe noutra dava no mesmo. Deixou de dar.
#
# 03/09/2026, ~09:57, máquina do dono, com `travar_versao.txt` na prévia:
#
#   09:57:43  código atualizado para v2.0.161 (travado)
#   09:57:43  código v2.0.161 exige motor v2.0.161; motor atual é v2.0.105
#   09:57:46  baixando motor novo de .../download/v2.0.120/Comprovantes...exe
#   09:57:56  download do motor ok (153 MB); trocando
#   09:58:30  código v2.0.161 exige motor v2.0.161; motor atual é v2.0.120
#   09:58:35  baixando motor novo de .../download/v2.0.120/Comprovantes...exe
#
# O código veio da tag travada (prévia v2.0.161) e o exe veio do
# `/releases/latest`, que devolve a última LIBERADA — a v2.0.120. O motor
# baixado não satisfazia o mínimo, o app reabria e baixava o MESMO de novo:
# laço, 152 MB por volta. E a segunda troca pegou o onefile da primeira ainda
# se extraindo, o que matou o app com "Failed to load Python DLL".

_A_PREVIA_QUE_EXIGE_MOTOR = [
    _release("v2.0.161", previa=True),   # a prévia em teste na máquina do dono
    _release("v2.0.120"),                # a última LIBERADA: o que o latest dá
    _release("v2.0.119"),
]
#: A v2.0.161 mexeu no motor, então o codigo.zip dela exige o exe dela.
_MINIMO_DA_PREVIA = {"v2.0.161": "v2.0.161"}


def test_travado_numa_previa_o_exe_vem_DELA_e_nao_da_latest(tmp_path,
                                                            monkeypatch):
    """O teste que reproduz o incidente de 03/09/2026.

    Trava na prévia v2.0.161, latest liberada na v2.0.120: o código vem da
    161 e o exe TAMBÉM tem de vir da 161. Vindo da 120, ele não satisfaz o
    mínimo que a 161 exige e a abertura seguinte baixa o mesmo arquivo outra
    vez — que é a definição do laço."""
    pasta, emb = _instalado(tmp_path, "v2.0.105")
    (tmp_path / "travar_versao.txt").write_text("v2.0.161\n", encoding="utf-8")
    falso = _fingir_rede(monkeypatch, _GitHubFalso(_A_PREVIA_QUE_EXIGE_MOTOR,
                                                   _MINIMO_DA_PREVIA))
    atualizador._atualizar_codigo(pasta, emb)

    v_codigo = (pasta / "versao.txt").read_text(encoding="utf-8").strip()
    assert v_codigo == "v2.0.161"
    assert (pasta / "motor_minimo.txt").read_text(
        encoding="utf-8").strip() == "v2.0.161"

    url, nome = atualizador._url_do_exe(v_codigo)
    assert "/releases/download/v2.0.161/" in url, url
    assert "v2.0.120" not in url, "o exe veio da release errada — é o laço"
    assert nome.lower().endswith(".exe")
    assert not any(u.endswith("/releases/latest") for u in falso.urls), \
        "perguntou ao latest: ele devolve a liberada, não a release do código"


def test_sem_trava_o_codigo_e_o_exe_vem_os_dois_da_liberada(tmp_path,
                                                            monkeypatch):
    """O caminho de todo dia, que não muda: sem trava é a `latest` que manda —
    e o exe vem dela, não da prévia que estiver por cima."""
    pasta, emb = _instalado(tmp_path, "v2.0.105")
    falso = _fingir_rede(monkeypatch, _GitHubFalso(
        [_release("v2.0.163", previa=True), _release("v2.0.162")],
        {"v2.0.162": "v2.0.162"}))
    atualizador._atualizar_codigo(pasta, emb)

    v_codigo = (pasta / "versao.txt").read_text(encoding="utf-8").strip()
    assert v_codigo == "v2.0.162"
    url, _ = atualizador._url_do_exe(v_codigo)
    assert "/releases/download/v2.0.162/" in url, url
    assert not any("v2.0.163" in u for u in falso.urls), \
        "a prévia entrou por algum lado"


def test_preparar_codigo_diz_de_que_release_o_codigo_veio(tmp_path,
                                                          monkeypatch):
    """A outra metade: de nada adianta `_url_do_exe` saber receber a release
    se quem o chama não disser qual é."""
    pasta, _ = _fingir_exe(tmp_path, monkeypatch, "v2.0.161", "v1.0.70",
                           travar="v2.0.161")
    (pasta / "motor_minimo.txt").write_text("v2.0.161\n", encoding="utf-8")

    recebido = []

    def _falso(minimo, tag=""):
        recebido.append((minimo, tag))
        return False                    # recusou: o app abre com o que tem

    monkeypatch.setattr(atualizador, "_oferecer_motor_novo", _falso)
    atualizador.preparar_codigo()
    assert recebido == [("v2.0.161", "v2.0.161")], recebido


def test_nao_baixa_motor_que_nao_satisfaz_o_minimo(monkeypatch):
    """A guarda contra o laço, e ela vale mesmo com a release certa.

    Uma release cujo `motor_minimo.txt` aponta ACIMA dela mesma (o "chutar
    para cima" da regra de ouro) pede um motor que não existe: baixar seria
    trocar o exe por um que continua abaixo do mínimo, e perguntar de novo na
    abertura seguinte. Aqui o app não baixa nada, não troca nada, e diz no log
    o que precisa ser feito."""
    registro = []
    monkeypatch.setattr(atualizador, "_logar", registro.append)
    falso = _GitHubFalso(_A_PREVIA_QUE_EXIGE_MOTOR)
    monkeypatch.setitem(sys.modules, "requests", falso)

    assert atualizador._oferecer_motor_novo("v2.0.161", "v2.0.120") is False
    assert falso.urls == [], "pediu à rede: são 152 MB para não servir"
    dito = "\n".join(registro)
    assert "v2.0.161" in dito and "v2.0.120" in dito, dito
    assert "não vou baixar" in dito and "laço" in dito, dito


def test_release_do_codigo_sem_o_exe_diz_qual_release_e_nao_baixa(monkeypatch):
    """Build que publicou o codigo.zip e morreu antes do executável. O erro
    tem de dizer QUAL release está incompleta — "a release mais nova" não
    aponta para nada quando a release do código não é a mais nova."""
    falso = _GitHubFalso([_release("v2.0.161", previa=True, com_exe=False),
                          _release("v2.0.120")])
    monkeypatch.setitem(sys.modules, "requests", falso)
    with pytest.raises(RuntimeError, match="v2.0.161"):
        atualizador._url_do_exe("v2.0.161")
    assert not any("/releases/download/" in u for u in falso.urls)


class _MessageboxFalso:
    def __init__(self):
        self.perguntas = []
        self.avisos = []

    def askyesno(self, titulo, _texto):
        self.perguntas.append(titulo)
        return False                    # "não, obrigado": o app abre como está

    def showwarning(self, titulo, _texto):
        self.avisos.append(titulo)


class _TkinterFalso:
    """Só o que `_oferecer_motor_novo` usa ANTES de baixar: `Tk()` e o
    `messagebox`. Existe para exercitar a decisão sem abrir janela nenhuma na
    máquina de quem roda a suíte."""

    class _Janela:
        def withdraw(self):
            pass

        def destroy(self):
            pass

    def __init__(self):
        self.messagebox = _MessageboxFalso()

    def Tk(self):
        return self._Janela()


def test_com_a_release_certa_a_guarda_deixa_passar(monkeypatch):
    """O contraexemplo que dá sentido à guarda: mínimo v2.0.161 e exe vindo da
    v2.0.161. Ela não pode barrar a troca legítima — que é o caminho de toda
    máquina quando entra biblioteca nova. Prova de que passou: a pergunta
    chegou a ser feita."""
    registro = []
    monkeypatch.setattr(atualizador, "_logar", registro.append)
    tk = _TkinterFalso()
    monkeypatch.setitem(sys.modules, "tkinter", tk)
    monkeypatch.setitem(sys.modules, "requests",
                        _GitHubFalso(_A_PREVIA_QUE_EXIGE_MOTOR))

    assert atualizador._oferecer_motor_novo("v2.0.161", "v2.0.161") is False
    assert tk.messagebox.perguntas, "a guarda barrou a troca legítima"
    assert any("recusado" in m for m in registro), registro


def _rmtree_que_deixa_a_casca(real):
    """O que o OneDrive fez na máquina de uma usuária em 02/10/2026: o
    `rmtree(..., ignore_errors=True)` da `codigo_velha` apagou os arquivos e
    deixou as pastas vazias, sem erro nenhum. Só nessa pasta — as outras
    limpezas (o temporário, a `codigo_nova`) seguem apagando de verdade."""
    def rmtree(caminho, ignore_errors=False, **kw):
        caminho = Path(caminho)
        if caminho.name != "codigo_velha":
            return real(caminho, ignore_errors=ignore_errors, **kw)
        for f in [p for p in caminho.rglob("*") if p.is_file()]:
            f.unlink()
    return rmtree


def test_codigo_velha_que_nao_se_apaga_nao_trava_a_atualizacao(tmp_path,
                                                                monkeypatch):
    """Com a casca da `codigo_velha` no lugar, o `rename` seguinte dava
    WinError 183 em TODA abertura: o app baixava a versão nova para a
    `codigo_nova` e continuava rodando a velha — 6 dias e 8 versões atrás,
    sem ninguém saber, porque o erro só ia para o `atualizacao.log`."""
    pasta, emb = _instalado(tmp_path)
    casca = tmp_path / "codigo_velha" / "anexar"
    casca.mkdir(parents=True)
    _fingir_rede(monkeypatch, _RequestsFalso("v1.0.78", _codigo_zip("v1.0.78")))
    monkeypatch.setattr(atualizador.shutil, "rmtree",
                        _rmtree_que_deixa_a_casca(shutil.rmtree))
    atualizador._atualizar_codigo(pasta, emb)
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v1.0.78"
    # e o caminho de volta continua sendo a anterior, não a casca
    velha = tmp_path / "codigo_velha"
    assert (velha / "versao.txt").read_text(encoding="utf-8").strip() == "v1.0.77"


def test_a_casca_presa_de_uma_abertura_anterior_e_tentada_de_novo(tmp_path,
                                                                   monkeypatch):
    """A casca renomeada não pode se acumular a cada abertura."""
    pasta, emb = _instalado(tmp_path)
    antiga = tmp_path / "codigo_velha.descartada-20261002-152233" / "anexar"
    antiga.mkdir(parents=True)
    _fingir_rede(monkeypatch, _RequestsFalso("v1.0.78", _codigo_zip("v1.0.78")))
    atualizador._atualizar_codigo(pasta, emb)
    assert not antiga.parent.exists()


# ------------------------------------- dois donos para o repositório (10/12/2026)
# Os repositórios saem de `gdiascabral` para a conta da empresa, `DEVMoraisEng`,
# numa noite combinada. A constante do repositório mora no MOTOR, então o exe
# que está nas máquinas tem de funcionar ANTES e DEPOIS da transferência sem
# depender de hora certa: pergunta primeiro ao dono novo e, só se ele responder
# 404 (o repositório ainda não está lá), ao dono velho. Qualquer outra falha
# (rede, 5xx, timeout) é falha — cair para o outro dono nela esconderia um
# GitHub fora do ar atrás de uma segunda tentativa.

_NOVO = "DEVMoraisEng/comprovantes-releases"
_VELHO = "gdiascabral/comprovantes-releases"


class _ErroDeRede(Exception):
    """O que o `requests` levanta num timeout: exceção no `get`, sem resposta."""


class _DoisDonos(_GitHubFalso):
    """O `_GitHubFalso`, mas sabendo de quem é cada endereço.

    `onde` diz em qual dono o repositório existe hoje; o outro responde 404,
    como o GitHub responde a repositório que não existe. `falha` põe um
    defeito num dono: um status (500) ou "timeout"."""

    def __init__(self, releases, onde, falha=None, minimos=None):
        super().__init__(releases, minimos)
        self.onde = onde
        self.falha = dict(falha or {})

    def get(self, url, **kw):
        dono = next((d for d in (_NOVO, _VELHO) if f"/{d}/" in url), None)
        assert dono, f"endereço fora dos dois repositórios: {url}"
        if dono in self.falha:
            self.urls.append(url)
            if self.falha[dono] == "timeout":
                raise _ErroDeRede("Read timed out")
            return _RespostaGitHub(status=self.falha[dono])
        if dono != self.onde:
            self.urls.append(url)
            return _RespostaGitHub(status=404)
        return super().get(url, **kw)


def _so_liberada(tag="v2.0.330"):
    return [_release(tag)]


def test_a_ordem_e_dono_novo_primeiro_e_velho_depois():
    assert atualizador.REPOS == (_NOVO, _VELHO)


def test_404_no_dono_novo_usa_o_velho(tmp_path, monkeypatch):
    """Antes da transferência: o dono novo ainda não tem o repositório."""
    pasta, emb = _instalado(tmp_path, "v2.0.322")
    registro = []
    falso = _DoisDonos(_so_liberada(), onde=_VELHO)
    monkeypatch.setattr(atualizador, "_logar", registro.append)
    monkeypatch.setitem(sys.modules, "requests", falso)
    atualizador._atualizar_codigo(pasta, emb)
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v2.0.330"
    assert falso.urls[0] == f"https://api.github.com/repos/{_NOVO}/releases/latest"
    assert falso.urls[1] == f"https://api.github.com/repos/{_VELHO}/releases/latest"
    assert any(_VELHO in m and "respondeu" in m for m in registro), registro


def test_200_no_dono_novo_nunca_pergunta_ao_velho(tmp_path, monkeypatch):
    """Depois da transferência: o dono velho não é chamado nem no download."""
    pasta, emb = _instalado(tmp_path, "v2.0.322")
    registro = []
    falso = _DoisDonos(_so_liberada(), onde=_NOVO)
    monkeypatch.setattr(atualizador, "_logar", registro.append)
    monkeypatch.setitem(sys.modules, "requests", falso)
    atualizador._atualizar_codigo(pasta, emb)
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v2.0.330"
    assert not any(_VELHO in u for u in falso.urls), falso.urls
    assert any(_NOVO in m and "respondeu" in m for m in registro), registro


def test_o_exe_tambem_cai_para_o_dono_velho_no_404(monkeypatch):
    falso = _DoisDonos([_release("v2.0.330", previa=True)], onde=_VELHO)
    _fingir_rede(monkeypatch, falso)
    url, _ = atualizador._url_do_exe("v2.0.330")
    assert "/releases/download/v2.0.330/" in url
    assert falso.urls == [
        f"https://api.github.com/repos/{_NOVO}/releases/tags/v2.0.330",
        f"https://api.github.com/repos/{_VELHO}/releases/tags/v2.0.330"]


@pytest.mark.parametrize("defeito", [500, 503, "timeout"])
def test_falha_que_nao_e_404_no_dono_novo_e_erro_sem_cair_no_velho(
        tmp_path, monkeypatch, defeito):
    """Um GitHub fora do ar não pode virar "tentei o outro e deu certo"."""
    pasta, emb = _instalado(tmp_path, "v2.0.322")
    falso = _DoisDonos(_so_liberada(), onde=_VELHO, falha={_NOVO: defeito})
    _fingir_rede(monkeypatch, falso)
    with pytest.raises((_Erro404, _ErroDeRede)):
        atualizador._atualizar_codigo(pasta, emb)
    assert not any(_VELHO in u for u in falso.urls), falso.urls
    assert (pasta / "versao.txt").read_text(encoding="utf-8").strip() == "v2.0.322"


def test_404_nos_dois_donos_continua_sendo_404(tmp_path, monkeypatch):
    """Sem release liberada em lugar nenhum: o erro sobe como antes, e o
    `preparar_codigo` o registra e abre o app com o que tem."""
    pasta, emb = _instalado(tmp_path, "v2.0.322")
    falso = _DoisDonos([_release("v2.0.330", previa=True)], onde=_NOVO)
    _fingir_rede(monkeypatch, falso)
    with pytest.raises(_Erro404):
        atualizador._atualizar_codigo(pasta, emb)
    assert all(u.endswith("/releases/latest") for u in falso.urls), falso.urls


class _MessageboxQueGuarda(_MessageboxFalso):
    """Responde "sim" à pergunta e guarda o TEXTO dos avisos."""

    def __init__(self):
        super().__init__()
        self.textos = []

    def askyesno(self, titulo, _texto):
        self.perguntas.append(titulo)
        return True

    def showwarning(self, titulo, texto):
        self.avisos.append(titulo)
        self.textos.append(texto)


@pytest.mark.parametrize("onde", [_VELHO, _NOVO])
def test_baixe_manualmente_aponta_para_o_dono_que_respondeu(monkeypatch, onde):
    monkeypatch.setattr(atualizador, "_logar", lambda *_: None)
    tk = _TkinterFalso()
    tk.messagebox = _MessageboxQueGuarda()
    monkeypatch.setitem(sys.modules, "tkinter", tk)
    monkeypatch.setitem(sys.modules, "requests",
                        _DoisDonos([_release("v2.0.330")], onde=onde))
    monkeypatch.setattr(atualizador, "_baixar_com_progresso",
                        lambda *a, **k: (False, "queda de rede"))
    assert atualizador._oferecer_motor_novo("v2.0.330", "v2.0.330") is False
    assert tk.messagebox.avisos, "não chegou ao aviso de download falhado"
    texto = " ".join(tk.messagebox.textos)
    assert f"github.com/{onde}/releases" in texto, texto
