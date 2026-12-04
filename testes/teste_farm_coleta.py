import os
import struct
import tempfile
import unittest
from unittest.mock import patch

import contador_almas as app
import pet_protocol as pp
from testes.teste_npcap import frame, varint


class ColetaFarm(unittest.TestCase):
    def setUp(self):
        self.eventos = []
        self.decoder = pp.Decoder(self.eventos.append)
        self.seq = 1000
        self.silenciar = patch.object(pp, "PROFESSION_TRACE_FILE", os.devnull)
        self.silenciar.start()
        self.addCleanup(self.silenciar.stop)

    def enviar(self, op, payload):
        pacote = frame(op, payload)
        self.decoder.segment("jogo", self.seq, pacote)
        self.seq += len(pacote)

    def anunciar(self, drop, item):
        dados = bytearray(65)
        dados[0] = 1
        struct.pack_into("<I", dados, 1, 9000)
        struct.pack_into("<IIII", dados, 29, 100, drop, item, 1)
        self.enviar(pp.OP_GROUND_DROP, dados)

    def coletar(self, drop, destinatario=100):
        self.enviar(pp.OP_LOOT_PICKUP, struct.pack("<HIIB", 0, destinatario, drop, 1))

    def ganhos(self):
        return [evento for evento in self.eventos if evento[0] == "farm_gain"]

    def test_so_conta_itens_coletados_e_ignora_almas(self):
        item = 110560022
        for drop in (1, 2, 3):
            self.anunciar(drop, item)
        self.anunciar(4, 534660144)
        self.coletar(4)
        self.coletar(1)
        self.coletar(1)
        self.coletar(2)
        self.coletar(3, destinatario=200)
        self.assertEqual(self.ganhos(), [("farm_gain", item, 1)] * 2)

    def test_avisos_dos_dois_formatos_em_qualquer_ordem(self):
        item = 110560022
        self.decoder.mob_codes[9000] = 2300171
        recebido = b"\x00\x3a" + varint(9000) + struct.pack("<III", item, 1, 0)
        for drop in (1, 2):
            self.anunciar(drop, item)
            if drop == 1:
                self.enviar(pp.OP_ITEM_ACQUIRED, recebido)
            self.coletar(drop)
            if drop == 2:
                self.enviar(pp.OP_ITEM_ACQUIRED, recebido)
        self.assertEqual(self.ganhos(), [("farm_gain", item, 1)] * 2)

    def test_remove_alma_salva_ao_reabrir(self):
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = os.path.join(pasta, "progresso.json")
            progresso = app.Progresso(arquivo)
            progresso.farm["534660144"] = {"qtd": 2, "nome": "Alma"}
            progresso.salvar()
            self.assertNotIn("534660144", app.Progresso(arquivo).farm)
