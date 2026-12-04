from core.database import Database

conexao = Database.connect()
cursor = conexao.cursor(dictionary=True)
cursor.execute("DESCRIBE itempedido_entrada")
columns = {row["Field"] for row in cursor.fetchall()}
cursor.close()

cursor = conexao.cursor()
changes = []

if "lote" not in columns:
    cursor.execute("ALTER TABLE itempedido_entrada ADD COLUMN lote VARCHAR(50) NULL")
    changes.append("lote")

if "local_id" not in columns:
    cursor.execute("ALTER TABLE itempedido_entrada ADD COLUMN local_id INT NULL")
    changes.append("local_id")

cursor.execute("""
    SELECT COUNT(*)
    FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = 'flowtech'
      AND TABLE_NAME = 'itempedido_entrada'
      AND INDEX_NAME = 'fk_itementrada_local'
""")
index_count = cursor.fetchone()[0]

if index_count == 0:
    cursor.execute("ALTER TABLE itempedido_entrada ADD INDEX fk_itementrada_local (local_id)")
    cursor.execute("""
        ALTER TABLE itempedido_entrada
        ADD CONSTRAINT fk_itementrada_local
        FOREIGN KEY (local_id)
        REFERENCES local_armazenamento(local_id)
    """)
    changes.append("index/foreign-key")

conexao.commit()
cursor.close()
conexao.close()
print("Atualizado:", ", ".join(changes) if changes else "schema já estava atualizado")
