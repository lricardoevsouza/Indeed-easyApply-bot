"""Testes das funções puras de ollama_qa.py (não precisam do Ollama nem do browser).

    python -m unittest discover -s tests
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ollama_qa import (MULTI_SEP, UNKNOWN, infer_kind, match_option, max_choices,  # noqa: E402
                       normalize_answer, parse_multi, parse_number, parse_options,
                       source_answer)


class TestOptions(unittest.TestCase):
    def test_parse_options(self):
        self.assertEqual(parse_options("Sim | Não"), ["Sim", "Não"])
        self.assertEqual(parse_options(["Selecione uma opção", "A", "a", "B"]), ["A", "B"])
        self.assertEqual(parse_options(""), [])

    def test_match_option(self):
        opts = ["Sim", "Não"]
        self.assertEqual(match_option("Sim", opts), "Sim")
        self.assertIsNone(match_option("Yes", opts))                 # sem conversão de idioma: o modelo escolhe
        self.assertEqual(match_option("Não.", opts), "Não")
        self.assertEqual(match_option("no", ["Yes", "No"]), "No")
        self.assertEqual(match_option("Ensino superior completo", ["Ensino médio", "Ensino superior completo"]),
                         "Ensino superior completo")
        self.assertEqual(match_option("Ensino superior complet", ["Ensino médio", "Ensino superior completo"]),
                         "Ensino superior completo")
        self.assertEqual(match_option("- Consigo aplicar de forma autônoma", ["Nunca utilizei.", "Consigo aplicar de forma autônoma."]),
                         "Consigo aplicar de forma autônoma.")


class TestNumber(unittest.TestCase):
    def test_parse_number(self):
        self.assertEqual(parse_number("R$ 8.000,00"), "8000")
        self.assertEqual(parse_number("8,000.50"), "8000.5")
        self.assertEqual(parse_number("2,5"), "2.5")
        self.assertEqual(parse_number("5 anos"), "5")
        self.assertIsNone(parse_number("nenhum"))

    def test_infer_kind(self):
        self.assertEqual(infer_kind("Quantos anos de experiência com Java?", "text", []), "number")
        self.assertEqual(infer_kind("Qual sua pretensão salarial?", "text", []), "number")
        self.assertEqual(infer_kind("Fale sobre você", "textarea", []), "text")
        self.assertEqual(infer_kind("Inglês?", "radio", ["Sim", "Não"]), "choice")
        self.assertEqual(infer_kind("Linguagens", "multi", ["Java", "Go"]), "multi")


class TestMulti(unittest.TestCase):
    def test_max_choices(self):
        self.assertEqual(max_choices("Please select top 3 options"), 3)
        self.assertEqual(max_choices("Escolha no máximo dois"), 2)
        self.assertEqual(max_choices("Quais linguagens?"), 0)

    def test_parse_multi(self):
        opts = ["Go", "Go-Lang", "Java", "Python"]
        self.assertEqual(parse_multi("Java; Go-Lang; Python", opts), ["Java", "Go-Lang", "Python"])
        self.assertEqual(parse_multi("Java; Go-Lang; Python", opts, 2), ["Java", "Go-Lang"])

    def test_parse_multi_sem_ponto_final(self):
        opts = ["Implementar lazy loading para módulos e rotas não essenciais no carregamento inicial.",
                "Otimizar o uso de Angular Material, garantindo que componentes sejam carregados apenas quando necessários.",
                "Aumentar a quantidade de chamadas AJAX para buscar dados de forma mais frequente."]
        raw = ("Implementar lazy loading para módulos e rotas não essenciais no carregamento inicial; Otimizar o uso de "
               "Angular Material, garantindo que componentes sejam carregados apenas quando necessários")
        self.assertEqual(parse_multi(raw, opts), opts[:2])

    def test_parse_multi_resposta_cortada(self):
        opts = ["Utilizar filas de mensagens com RabbitMQ para desacoplar os serviços.", "Compartilhar um banco de dados."]
        self.assertEqual(parse_multi("Utilizar filas de mensagens com RabbitMQ para desac", opts), opts[:1])


class TestNormalize(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_answer('"Sim."', "choice", ["Sim", "Não"]), "Sim")
        self.assertEqual(normalize_answer("Não sei", "text", []), UNKNOWN)
        self.assertEqual(normalize_answer("unknown", "number", []), UNKNOWN)
        self.assertEqual(normalize_answer("<think>x</think> 7 anos", "number", []), "7")
        self.assertEqual(normalize_answer("Java; Python", "multi", ["Java", "Python", "Go"]), f"Java{MULTI_SEP}Python")
        self.assertIsNone(normalize_answer("", "text", []))
        self.assertIsNone(normalize_answer("talvez", "choice", ["Sim", "Não"]))


class TestSource(unittest.TestCase):
    def test_source_answer(self):
        opts = ["Site da Zallpy (Carreiras)", "Indicação de colaborador",
                "Portais de vagas (Indeed, InfoJobs, Glassdoor, Vagas.com etc.)", "Outro"]
        self.assertEqual(source_answer("Onde você encontrou nossa vaga?", opts), opts[2])
        self.assertEqual(source_answer("Como você soube da vaga?", ["LinkedIn", "Sites de emprego", "Outro"]),
                         "Sites de emprego")
        self.assertEqual(source_answer("How did you hear about us?", ["Indeed", "LinkedIn"]), "Indeed")
        self.assertIsNone(source_answer("Onde você mora?", opts))
        self.assertIsNone(source_answer("Onde você encontrou nossa vaga?", ["LinkedIn", "Outro"]))


if __name__ == "__main__":
    unittest.main()
