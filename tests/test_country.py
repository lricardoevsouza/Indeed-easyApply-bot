"""Testes do país da vaga (JOB_COUNTRY / domínio da SEARCH_URL).   python -m unittest discover -s tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import Config, country_from_url  # noqa: E402


class TestCountry(unittest.TestCase):
    def test_dominio(self):
        self.assertEqual(country_from_url("https://br.indeed.com/jobs?q=x"), "Brazil")
        self.assertEqual(country_from_url("https://th.indeed.com/jobs?q=x"), "Thailand")
        self.assertEqual(country_from_url("https://hk.indeed.com/jobs"), "Hong Kong")
        self.assertEqual(country_from_url("https://www.indeed.com/jobs"), "United States")
        self.assertEqual(country_from_url("https://zz.indeed.com/jobs"), "")
        self.assertEqual(country_from_url("https://example.com/jobs"), "")

    def test_job_country_tem_prioridade(self):
        self.assertEqual(Config(search_url="https://th.indeed.com/jobs").country(), "Thailand")
        self.assertEqual(Config(search_url="https://th.indeed.com/jobs", job_country=" Japan ").country(), "Japan")


if __name__ == "__main__":
    unittest.main()
