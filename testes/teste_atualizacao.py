import io
import os
import tempfile
import unittest
import zipfile
from unittest.mock import patch

import contador_almas as app


class Atualizacao(unittest.TestCase):
    def test_versao_publicada_igual_ao_programa(self):
        caminho = os.path.join(os.path.dirname(app.__file__), "version.txt")
        with open(caminho, encoding="ascii") as arquivo:
            self.assertEqual(arquivo.read().strip(), app.VERSAO)

    def test_atualizador_substitui_versao_e_pacote_de_icones(self):
        with tempfile.TemporaryDirectory() as pasta:
            arquivos = {
                "version.txt": (app.VERSAO + "\n").encode(),
                "class_icons.zip": b"novo pacote",
            }
            with patch.object(app, "baixar_texto", side_effect=lambda url, timeout=20:
                              arquivos.get(url.split("/")[-1], b"recurso")):
                app.aplicar_atualizacao(f'VERSAO = "{app.VERSAO}"\n'.encode(), pasta)
            for nome, esperado in arquivos.items():
                with open(os.path.join(pasta, nome), "rb") as arquivo:
                    self.assertEqual(arquivo.read(), esperado)

    def test_icones_extraidos_acompanham_o_pacote_novo(self):
        with tempfile.TemporaryDirectory() as pasta:
            def pacote(conteudo):
                memoria = io.BytesIO()
                with zipfile.ZipFile(memoria, "w") as zipado:
                    zipado.writestr("classe.png", b"\x89PNG\r\n\x1a\n" + conteudo)
                return memoria.getvalue()

            caminho = os.path.join(pasta, "class_icons.zip")
            with patch.object(app, "BASE", pasta), patch.object(app, "CLASS_ICON_FILES", {"x": "classe.png"}):
                with open(caminho, "wb") as arquivo:
                    arquivo.write(pacote(b"antigo"))
                app.garantir_icones_classes()
                with open(caminho, "wb") as arquivo:
                    arquivo.write(pacote(b"novo"))
                app.garantir_icones_classes()
            with open(os.path.join(pasta, "class_icons", "classe.png"), "rb") as arquivo:
                self.assertTrue(arquivo.read().endswith(b"novo"))
