"""Testes dos filtros SKIP_TITLE_WORDS / SKIP_COMPANIES / REQUIRE_TITLE_WORDS.   python -m unittest discover -s tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from form_filler import SKIP_QUESTION  # noqa: E402
from scripted import skip_reason  # noqa: E402


class TestSkip(unittest.TestCase):
    def test_titulo(self):
        self.assertIn("Júnior", skip_reason("Desenvolvedor Back End JUNIOR", "Starta", ["Júnior"], []))
        self.assertNotEqual(skip_reason("Desenvolvedor(a) SAP Commerce Cloud", "DEVGO", ["sap"], []), "")
        self.assertEqual(skip_reason("Desenvolvedor Jrs", "X", ["Jr"], []), "")          # palavra inteira
        self.assertIn("Full Stack", skip_reason("Dev Full  Stack Java", "X", ["Full Stack"], []))
        self.assertEqual(skip_reason("Desenvolvedor Java", "X", [], []), "")

    def test_empresa(self):
        self.assertIn("Évertec Brasil", skip_reason("Dev", "Evertec Brasil", [], ["Évertec Brasil"]))  # sem acento/caixa
        self.assertNotEqual(skip_reason("Dev", "EVERTEC  BRASIL", [], ["evertec brasil"]), "")
        self.assertEqual(skip_reason("Dev", "Evertec Brasil", [], ["Evertec"]), "")    # nome tem que ser igual
        self.assertEqual(skip_reason("Dev", "", [], ["Evertec"]), "")

    def test_palavras_obrigatorias(self):
        req = ["Java", "Backend", "Software Engineer"]
        self.assertEqual(skip_reason("Desenvolvedor JAVA Sênior", "X", [], [], req), "")
        self.assertEqual(skip_reason("Sr. Software  Engineer", "X", [], [], req), "")
        self.assertIn("REQUIRE_TITLE_WORDS", skip_reason("Desenvolvedor Python", "X", [], [], req))
        self.assertNotEqual(skip_reason("Dev JavaScript", "X", [], [], req), "")      # palavra inteira
        self.assertEqual(skip_reason("Desenvolvedor Python", "X", [], [], []), "")     # vazio = não filtra
        self.assertIn("Pleno", skip_reason("Java Pleno", "X", ["Pleno"], [], req))    # exclusão vence


class TestRequisitosNaoAtendidos(unittest.TestCase):
    def test_tela_de_requisitos(self):
        from scripted import unmet_requirements
        t = ("https://smartapply.indeed.com/x Save and close 56% It looks like you don’t meet these employer "
             "requirements You may not hear back from the employer based on your responses to their questions. "
             "Work authorization: Yes (Required) Education: Bachelor's (Required) Return to job search Apply anyway")
        self.assertEqual(unmet_requirements(t), "Work authorization: Yes (Required); Education: Bachelor's (Required)")
        self.assertEqual(unmet_requirements("It looks like you don't meet these employer requirements"), "")
        self.assertIsNone(unmet_requirements("Do you have work authorization? Yes No Continue"))
        # "apply anyway" num texto comum da vaga NÃO é a tela de requisitos
        self.assertIsNone(unmet_requirements("Don't meet every qualification? Apply anyway! Continue"))
        # outra frase antes do item: o rótulo não leva o resto da frase
        t2 = "you don't meet these employer requirements Based on your answers. Visa: Yes (Required) Apply anyway"
        self.assertEqual(unmet_requirements(t2), "Visa: Yes (Required)")


class TestSkipQuestion(unittest.TestCase):
    def test_pergunta_que_cita_curriculo_nao_e_pulada(self):
        q = "Qual opção melhor descreve seu nível de proficiência em inglês, conforme declarado em seu currículo?"
        self.assertIsNone(SKIP_QUESTION.search(q))

    def test_curriculo_e_carta_sao_pulados(self):
        for q in ("Currículo", "Carta de apresentação (opcional)", "Cover letter", "Anexe seu currículo"):
            self.assertIsNotNone(SKIP_QUESTION.search(q), q)


if __name__ == "__main__":
    unittest.main()
