
from core.crud_base import CrudBase
from core.database import Database
from core.validator import Validator


class Estoque(CrudBase):
    table = "estoque"
    primary_key = "estoque_id"

    fields = [
        "quantidade",
        "produto_id",
        "local_id",
        "lote"
    ]

    def __init__(
        self,
        quantidade=None,
        produto_id=None,
        lote=None,
        local_id=None,
        id=None,
        estoque_id=None
    ):
        self.estoque_id = estoque_id if estoque_id is not None else id
        self.quantidade = quantidade
        self.produto_id = produto_id
        self.local_id = local_id
        self.lote = lote

    def validate(self):
        erros = [
            Validator.required(self.quantidade, "quantidade"),
            Validator.required(self.produto_id, "produto_id"),
            Validator.required(self.lote, "lote"),
        ]

        return [erro for erro in erros if erro]

    @classmethod
    def has_related_records(cls, estoque_id):
        conexao = Database.connect()
        cursor = conexao.cursor(buffered=True)

        try:
            sql = f"SELECT COUNT(*) FROM {cls.table} WHERE {cls.primary_key} = %s"
            cursor.execute(sql, (estoque_id,))
            resultado = cursor.fetchone()

            total = resultado[0] if resultado else 0

            return total > 0

        finally:
            cursor.close()
            conexao.close()

    @classmethod
    def safe_delete(cls, estoque_id):
        if cls.has_related_records(estoque_id):
            return super().delete(estoque_id)

        raise ValueError("Estoque não encontrado ou já excluído.")
    
    @classmethod
    def obter_quantidade_total(cls, produto_id):
        conexao = Database.connect()
        cursor = conexao.cursor()

        try:
            sql = """
                SELECT COALESCE(SUM(quantidade), 0)
                FROM estoque
                WHERE produto_id = %s
            """
            cursor.execute(sql, (produto_id,))
            resultado = cursor.fetchone()

            return resultado[0] if resultado else 0

        finally:
            cursor.close()
            conexao.close()

    @classmethod
    def obter_limite_maximo(cls, produto_id):
        """Busca a capacidade máxima cadastrada para o produto."""
        conexao = Database.connect()
        cursor = conexao.cursor()

        try:
            sql = """
                SELECT capacidade_maxima
                FROM limites_estoque
                WHERE produto_id = %s
                LIMIT 1
            """
            cursor.execute(sql, (produto_id,))
            resultado = cursor.fetchone()

            return resultado[0] if resultado else None

        finally:
            cursor.close()
            conexao.close()
