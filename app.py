from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify
import json
from decimal import Decimal, InvalidOperation
# importação para conexão com banco
from core.database import Database

from mqtt_manager import mqtt_manager

# importações das classes
from models.itempedido_entrada import ItemPedidoEntrada
from models.itempedido_saida import ItemPedidoSaida
from models.cliente import Cliente 
from models.fornecedor import Fornecedor
from models.funcionario import Funcionario
from models.produto import Produto
from models.pedido import Pedido
from models.estoque import Estoque
from models.pedido_entrada import PedidoEntrada
from models.pedido_saida import PedidoSaida
from models.sensor import Sensor
from models.configuracao import Configuracao
from models.notificacao import Notificacao
from models.local_armazenamento import LocalArmazenamento

# importação de cors
from flask_cors import CORS

# limpar nome de arquivos enviados por upload
from werkzeug.utils import secure_filename

#chatbot
from chatbot.respostas import gerar_resposta

# importação para o banco
import mysql.connector

# para validar textos
import re

# para manipular diretórios, caminhos de pastas e salvar arquivos de upload
import os

import threading
import serial
import time

app = Flask(__name__)
app.secret_key = "chave_secreta"
CORS(app)

mqtt_manager.start()

def to_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default    
    
# --- FUNÇÃO AUXILIAR DE BANCO DADOS PARA LEITURAS ---

def leituras(limite=20):
    try:
        conn = obter_conexao()
        cursor = conn.cursor(dictionary=True)

        query = """
            SELECT id, device_id, sensor, temperatura,
                   umidade, rfid_uid,
                   DATE_FORMAT(timestamp, '%H:%i:%s') AS horario
            FROM leituras
            WHERE sensor = 'DHT11'
            ORDER BY timestamp DESC
            LIMIT %s
        """

        cursor.execute(query, (limite,))
        resultados = cursor.fetchall()

        cursor.close()
        conn.close()

        lista_ordenada = list(reversed(resultados))

        TEMP_MIN = 19.0
        TEMP_MAX = 20.0

        for item in lista_ordenada:

            temp = item.get('temperatura')

            item['led1'] = (
                1 if temp is not None and float(temp) < TEMP_MIN else 0
            )

            item['led2'] = (
                1 if temp is not None and float(temp) > TEMP_MAX else 0
            )

        return lista_ordenada

    except Exception as e:
        print(f"[ERRO BANCO]: {e}")
        return []

# FUNÇÕES AUXILIARES PARA NOTIFICAÇÃO
def preparar_itens_entrada(itens_json):
    try:
        itens = json.loads(itens_json)
    except (TypeError, json.JSONDecodeError):
        raise ValueError("Os itens enviados são inválidos.")

    if not isinstance(itens, list) or not itens:
        raise ValueError("Adicione pelo menos um produto.")

    itens_preparados = []

    for item in itens:
        try:
            produto_id = int(item["produto_id"])
            quantidade = int(item["quantidade"])
            preco_custo = Decimal(str(item["preco_custo"]))
            rua = str(item["rua"]).strip()
            prateleira = int(item["prateleira"])
            lote = str(item["lote"]).strip()
        except (KeyError, TypeError, ValueError, InvalidOperation):
            raise ValueError("Verifique os dados dos produtos adicionados.")

        if produto_id <= 0 or quantidade <= 0:
            raise ValueError("Produto e quantidade precisam ser válidos.")

        if not preco_custo.is_finite() or preco_custo < 0:
            raise ValueError("O preço de custo é inválido.")

        if not rua or not lote or prateleira <= 0:
            raise ValueError("Informe a rua, a prateleira e o lote.")

        local = LocalArmazenamento.buscar_por_localizacao(
            rua,
            prateleira
        )

        if not local:
            raise ValueError(
                f"Não foi encontrado o local: rua {rua}, "
                f"prateleira {prateleira}."
            )

        itens_preparados.append({
            "produto_id": produto_id,
            "quantidade": quantidade,
            "preco_custo": preco_custo,
            "lote": lote,
            "local_id": local["local_id"]
        })

    return itens_preparados


def preparar_itens_saida(itens_json):
    try:
        itens = json.loads(itens_json)
    except (TypeError, json.JSONDecodeError):
        raise ValueError("Os itens enviados são inválidos.")

    if not isinstance(itens, list) or not itens:
        raise ValueError("Adicione pelo menos um produto.")

    itens_preparados = []
    estoques_utilizados = set()

    for item in itens:
        try:
            produto_id = int(item["produto_id"])
            estoque_id = int(item["estoque_id"])
            quantidade = int(item["quantidade"])
            preco_venda = Decimal(str(item["preco_venda"]))

        except (KeyError, TypeError, ValueError, InvalidOperation):
            raise ValueError(
                "Verifique os dados dos produtos adicionados."
            )

        if produto_id <= 0 or estoque_id <= 0 or quantidade <= 0:
            raise ValueError(
                "Produto, estoque e quantidade precisam ser válidos."
            )

        if not preco_venda.is_finite() or preco_venda < 0:
            raise ValueError("O preço de venda é inválido.")

        # Impede que o mesmo estoque seja enviado em vários itens.
        # Isso evita inconsistências na validação das quantidades.
        if estoque_id in estoques_utilizados:
            raise ValueError(
                "O mesmo estoque foi adicionado mais de uma vez. "
                "Agrupe as quantidades em um único item."
            )

        estoques_utilizados.add(estoque_id)

        itens_preparados.append({
            "produto_id": produto_id,
            "estoque_id": estoque_id,
            "quantidade": quantidade,
            "preco_venda": preco_venda
        })

    return itens_preparados


def obter_local_id(rua_cor, prateleira_numero):
    local = LocalArmazenamento.buscar_por_localizacao(
        rua_cor,
        prateleira_numero
    )

    if not local:
        raise ValueError(
            f"Local não encontrado: Rua {rua_cor}, "
            f"Prateleira {prateleira_numero}."
        )

    return local["local_id"]

def notificar_todos(tipo, titulo, mensagem, link=None):
    conexao = None
    cursor = None

    try:
        conexao = Database.connect()
        cursor = conexao.cursor()

        cursor.execute("""
            SELECT funcionario_id
            FROM funcionario
        """)

        funcionarios = cursor.fetchall()

        for funcionario in funcionarios:
            funcionario_id = funcionario[0]

            try:
                Notificacao.criar(
                    funcionario_id=funcionario_id,
                    tipo=tipo,
                    titulo=titulo,
                    mensagem=mensagem,
                    link=link
                )

            except Exception as erro:
                print(
                    f"Erro ao notificar funcionário "
                    f"{funcionario_id}: {erro}"
                )

    except Exception as erro:
        print(f"Erro ao enviar notificações: {erro}")

    finally:
        if cursor:
            cursor.close()

        if conexao and conexao.is_connected():
            conexao.close()


# --- ROTA API PARA O GRÁFICO ---
@app.route('/api/dados-grafico', methods=['GET'])
def obter_dados_grafico():
    try:
        dados = leituras(limite=20)
        return jsonify(dados), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 500

    
# --- LANDINGPAGE ---
@app.route("/")
def index():
    return render_template("landingPage.html")

# --- LOGIN ---
@app.route("/login")
def login():
    return render_template("tela_login.html")

# --- ROTAS E FUNÇÕES LOGIN ---
def to_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default

def get_usuario_form():
    return {
        "email": request.form.get("email", "").strip(),
        "senha": request.form.get("senha", "").strip(),
    }
    
    
@app.route("/login_auth", methods=['POST'])
def login_auth():
    email = request.form.get('email')
    senha = request.form.get('password')

    funcionario = Funcionario.autenticar(email, senha)

    if funcionario:
        session['funcionario_id'] = funcionario['funcionario_id']
        
        flash("Login realizado com sucesso!", "sucesso")
        return redirect(url_for('dashboard'))
    else:
        flash("Email ou senha inválidos", "erro")
        return redirect(url_for('login')) 


# --- DASHBOARD ---
@app.route('/dashboard')
def dashboard():
    lista_clientes = Cliente.find_all()
    lista_produtos = Produto.find_all()
    lista_fornecedores = Fornecedor.find_all()
    lista_funcionarios = Funcionario.find_all()

    # Envia tudo para o HTML
    return render_template(
        'dashboard.html', 
        clientes=lista_clientes, 
        produtos=lista_produtos, 
        fornecedores=lista_fornecedores, 
        funcionarios=lista_funcionarios,
    )


# --- MEU PERFIL ---
@app.route('/perfil')
def perfil():
    funcionario_id = session.get('funcionario_id')
    
    # SEGURANÇA: Se não tiver ninguém logado na sessão, joga para a tela de login
    if not funcionario_id:
        return redirect(url_for('login'))
    
    conexao = obter_conexao()
    cursor = conexao.cursor(dictionary=True) 
    
    try:
        # Usamos fetchone() pois cada ID pertence a apenas um funcionário
        cursor.execute("SELECT nome, e_mail, cargo FROM funcionario WHERE funcionario_id = %s", (funcionario_id,))
        funcionario_dados = cursor.fetchone()

        cursor.execute("SELECT caminho_arquivo FROM fotos_perfil WHERE funcionario_id = %s AND atual = TRUE", (funcionario_id,))
        resultado_foto = cursor.fetchone()
        
        if resultado_foto:
            foto_do_banco = resultado_foto['caminho_arquivo']
        else:
            foto_do_banco = 'imagens/sem-foto.png'

    except mysql.connector.Error as erro:
        print(f"Erro ao buscar dados do perfil: {erro}")
        funcionario_dados = None
        foto_do_banco = 'imagens/sem-foto.png'
        
    finally:
        cursor.close()
        conexao.close()
    
    return render_template('configuracao.html', usuario_foto=foto_do_banco, funcionario=funcionario_dados)

# --- ROTAS IMAGEM DE PERFIL ---
PASTA_FOTOS = 'static/uploads/produtos'

PASTA_UPLOADS = 'static/uploads/'
app.config['UPLOAD_FOLDER'] = PASTA_UPLOADS

# Conexão com o banco
def obter_conexao():
    return mysql.connector.connect(
    host = "localhost",
    user = "root",
    password = "123456",
    database = "flowtech"
    )

@app.route('/editar-perfil', methods=['POST'])
def editar_perfil():
    funcionario_id = session.get('funcionario_id')
    telefone = request.form.get('telefone')
    data_nascimento = request.form.get('data_nascimento')
    setor = request.form.get('setor')
    cargo = request.form.get('cargo')
    sobre_mim = request.form.get('sobre_mim')
    
    funcionario_id = session.get('funcionario_id')
    
    # SEGURANÇA: Se não tiver ninguém logado na sessão, joga o usuário para a tela de login
    if not funcionario_id:
        return redirect(url_for('login'))
    
    if 'foto' in request.files:
        arquivo = request.files['foto']
        
        if arquivo and arquivo.filename != '':
            nome_seguro = secure_filename(arquivo.filename)
            nome_final = f"{funcionario_id}_{nome_seguro}"
            
            caminho_salvar = os.path.join(app.config['UPLOAD_FOLDER'], nome_final)
            
            pasta_destino = os.path.dirname(caminho_salvar)
            os.makedirs(pasta_destino, exist_ok=True)
            
            arquivo.save(caminho_salvar)
            
            # Força o uso de barras normais para o navegador conseguir ler no HTML
            caminho_banco = f"uploads/{nome_final}".replace("\\", "/")
            
            conexao = obter_conexao()
            cursor = conexao.cursor()
            
            try:
                cursor.execute("UPDATE fotos_perfil SET atual = FALSE WHERE funcionario_id = %s", (funcionario_id,))
                
                comando_insert = "INSERT INTO fotos_perfil (funcionario_id, caminho_arquivo, atual) VALUES (%s, %s, TRUE)"
                cursor.execute(comando_insert, (funcionario_id, caminho_banco))
                
                conexao.commit()
            except mysql.connector.Error as erro:
                print(f"Erro ao gravar foto no banco: {erro}")
            finally:
                cursor.close()
                conexao.close()

    # Redireciona de volta para a rota de visualização para atualizar a tela
    return redirect(url_for('perfil'))

@app.route('/remover-foto')
def remover_foto():
    funcionario_id = session.get('funcionario_id', 6)
    
    conexao = obter_conexao()
    cursor = conexao.cursor(dictionary=True)
    
    try:
        cursor.execute("SELECT caminho_arquivo FROM fotos_perfil WHERE funcionario_id = %s AND atual = TRUE", (funcionario_id,))
        resultado = cursor.fetchone()
        
        if resultado:
            caminho_banco = resultado['caminho_arquivo']
            caminho_computador = os.path.join('static', caminho_banco)
            
            if os.path.exists(caminho_computador):
                os.remove(caminho_computador)
            
            cursor.execute("DELETE FROM fotos_perfil WHERE funcionario_id = %s", (funcionario_id,))
            conexao.commit()
            
    except mysql.connector.Error as erro:
        print(f"Erro ao remover foto do banco: {erro}")
    finally:
        cursor.close()
        conexao.close()
        
    # volta para a imagem de perfil cinza (padrão)
    return redirect(url_for('perfil'))


# --- ROTAS DE CLIENTE ---
def to_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default

def get_cliente_form():
    return {
        "nome": request.form.get("nome", "").strip(),
        "cnpj": request.form.get("cnpj", "").strip(),
        "e_mail": request.form.get("e_mail", "").strip(),
        "endereco": request.form.get("endereco", "").strip(),
        "telefone": request.form.get("telefone", "").strip(),
    }


@app.route('/clientes')
def listar_clientes():
    lista = Cliente.find_all() 
    return render_template("lista.html", clientes=lista)


@app.route("/cliente/novo")
def novo_cliente():
    return render_template("formulario_cliente.html", cliente=None)


@app.route('/cliente/salvar', methods=['POST'])
def salvar_cliente():
    try:
        dados = get_cliente_form()
        novo_cliente = Cliente(**dados) 
        
        erros = novo_cliente.validate()
        
        if erros:
            for erro in erros:
                flash(erro, "erro")

            return redirect(url_for('listar_clientes')) 

        novo_cliente.insert()
        flash("Cliente cadastrado com sucesso!", "sucesso")
        return redirect(url_for('listar_clientes'))

    except Exception as e:
        flash(f"Não foi possível salvar: Dados inválidos ou incorretos.", "erro")
        return redirect(url_for('listar_clientes'))


@app.route("/cliente/excluir/<int:id>", methods=["GET", "POST"])
def excluir_cliente(id):
    try:
        Cliente.safe_delete(id) 
        flash("Cliente excluído com sucesso.", "sucesso")
    except Exception as e:
        flash(f"Erro ao excluir cliente: {e}", "erro")
    return redirect(url_for('listar_clientes'))


# --- ROTAS DE FORNECEDORES ---
@app.route('/fornecedores')
def fornecedores():
    # Busca a lista para a tabela abaixo do formulário
    dados = Fornecedor.find_all() 
    return render_template("formulario_fornecedor.html", fornecedores=dados, fornecedor=None)

@app.route('/fornecedores/editar/<int:fornecedor_id>')
def editar_fornecedor(fornecedor_id):
    f = Fornecedor.find_by_id(fornecedor_id)
    dados = Fornecedor.find_all()
    return render_template("formulario_fornecedor.html", fornecedores=dados, fornecedor=f)

@app.route("/api/fornecedor/<int:fornecedor_id>", methods=['POST'])
def api_fornecedor(fornecedor_id):
    # 1. Pega os dados brutos da tela
    nome = request.form.get('nome')
    cnpj = request.form.get('CNPJ') or request.form.get('cnpj') 
    email = request.form.get('e_mail')
    telefone = request.form.get('telefone')
    endereco = request.form.get('endereco')

    # 2. Limpa as máscaras do CNPJ antes de mandar para o objeto
    if cnpj:
        cnpj = re.sub(r'\D', '', cnpj)

    # 3. Cria a instância do Fornecedor
    f = Fornecedor(nome=nome, cnpj=cnpj, e_mail=email, telefone=telefone, endereco=endereco)

    # 4. DISPARA A VALIDAÇÃO
    erros_validacao = f.validate()

    # 5. SE HOUVER ERROS: Envia os alertas e INTERROMPE o salvamento
    if erros_validacao:
        for erro in erros_validacao:
            flash(erro, "erro") # Envia a mensagem para o HTML
        
        # Redireciona de volta para não executar o código abaixo
        if fornecedor_id > 0:
            return redirect(url_for('editar_fornecedor', fornecedor_id=fornecedor_id))
        return redirect(url_for('fornecedores'))

    # 6. SE NÃO HOUVER ERROS: Atualiza o objeto com os dados formatados e grava no banco
    if fornecedor_id == 0:
        # Se o seu método f.insert() não ler do self.nome atualizado, mude para passar os dados limpos:
        f.insert() 
        flash("Fornecedor cadastrado com sucesso!", "success")
    else:
        f.update(fornecedor_id) 
        flash("Fornecedor atualizado com sucesso!", "success")

    return redirect(url_for('fornecedores'))

@app.route("/fornecedores/excluir/<int:id>", methods=["GET", "POST"]) # Adicionado GET para o link funcionar
def excluir_fornecedor(id):
    try:
        Fornecedor.safe_delete(id) 
        flash("Fornecedor excluído com sucesso.", "sucesso")
    except Exception as e:
        flash(f"Erro ao excluir fornecedor: {e}", "erro")
    return redirect(url_for('fornecedores'))


# --- ROTAS DE FUNCIONÁRIOS ---
def get_funcionario_form():
    return {
        "nome": request.form.get("nome"),
        "CPF": request.form.get("CPF"),
        "e_mail": request.form.get("e_mail"),
        "setor": request.form.get("setor"),
        "cargo": request.form.get("cargo"),
        "salario": request.form.get("salario"),
        "turno": request.form.get("turno"),
        "senha": request.form.get("senha"),
        "telefone": request.form.get("telefone"),
        "data_nascimento": request.form.get("data_nascimento"),
    }
    
@app.route("/funcionarios")
def funcionarios():
    return render_template("formulario_funcionario.html")

@app.route("/funcionario/salvar", methods=["POST"])
def salvar_funcionario():
    dados = get_funcionario_form()
    funcionario = Funcionario(**dados)

    try:
        funcionario.insert()
        flash("Funcionário cadastrado com sucesso!", "sucesso")
        return redirect(url_for("funcionarios"))
    except Exception as e:
        flash(f"Erro ao cadastrar: {e}", "erro")
        return redirect(url_for("funcionarios"))
    
@app.route("/api/funcionario/<int:funcionario_id>", methods=['POST'])
def api_funcionario(funcionario_id):
    # Coleta todos os campos da tela
    nome = request.form.get('nome')
    cpf = request.form.get('CPF') or request.form.get('cpf')
    email = request.form.get('e_mail')
    setor = request.form.get('setor')
    cargo = request.form.get('cargo')
    salario = request.form.get('salario')
    turno = request.form.get('turno')
    senha = request.form.get('senha')
    telefone = request.form.get('telefone')
    data_nascimento = request.form.get('data_nascimento')

    # Cria o objeto do funcionário
    f = Funcionario(
        nome=nome, CPF=cpf, e_mail=email, setor=setor, cargo=cargo,
        salario=salario, turno=turno, senha=senha, telefone=telefone, 
        data_nascimento=data_nascimento
    )

    # Dispara a validação integrada
    erros_validacao = f.validate()

    if erros_validacao:
        for erro in erros_validacao:
            flash(erro, "erro")
        
        if funcionario_id > 0:
            return redirect(url_for('editar_funcionario', funcionario_id=funcionario_id))
        return redirect(url_for('funcionarios'))

    # Salva no banco de dados se passar na validação
    try:
        if funcionario_id == 0:
            f.insert()
            flash("Funcionário cadastrado com sucesso!", "success")
        else:
            f.update(funcionario_id)
            flash("Funcionário atualizado com sucesso!", "success")
    except Exception as e:
        flash(f"Erro ao salvar no banco de dados: {e}", "erro")

    return redirect(url_for('funcionarios'))



# --- ROTAS DE PEDIDOS ---
def verificar_estoque(quantidade=0):
    if quantidade > 0:
        return "Estoque disponível"
    else:
        return "Estoque indisponível"

@app.route("/pedidos")
def menu_pedidos():
    return render_template("escolha_movimentacao.html")


@app.route("/direcionar_movimentacao", methods=["POST"])
def direcionar_movimentacao():
    tipo = request.form.get("tipo_movimentacao")
    
    if tipo == "entrada":
        return redirect(url_for("nova_entrada"))
    elif tipo == "saida":
        return redirect(url_for("nova_saida")) 
        
    return redirect(url_for("menu_pedidos"))


# --- entrada  ---
@app.route("/pedidos/nova-entrada")
def nova_entrada():
    todos_fornecedores = Fornecedor.find_all() or []
    todos_produtos = Produto.find_all() or []
    todos_funcionarios = Funcionario.find_all() or []

    conexao = None
    cursor = None

    # Inicializa as listas
    historico_entrada = []
    todos_locais = []

    try:
        conexao = Database.connect()
        cursor = conexao.cursor(dictionary=True)

        cursor.execute("""
            SELECT
                pe.pedido_entrada_id,
                pe.data_hora,
                pe.status_pedido,
                pe.descricao,
                f.nome AS fornecedor,

                GROUP_CONCAT(
                    DISTINCT i.produto_id
                    ORDER BY i.produto_id
                    SEPARATOR ', '
                ) AS produtos_ids,

                COALESCE(
                    SUM(ips.quantidade * ips.preco_venda),
                    0
                ) AS valor_total

                GROUP_CONCAT(
                    DISTINCT i.lote
                    ORDER BY i.lote
                    SEPARATOR ', '
                ) AS lotes

            FROM pedido_entrada pe

            LEFT JOIN itempedido_entrada i
                ON i.pedido_entrada_id = pe.pedido_entrada_id

            LEFT JOIN fornecedor f
                ON f.fornecedor_id = pe.fornecedor_id

            GROUP BY
                pe.pedido_entrada_id,
                pe.data_hora,
                pe.status_pedido,
                pe.descricao,
                f.nome

            ORDER BY pe.pedido_entrada_id DESC
        """)

        historico_entrada = cursor.fetchall()

        cursor.execute("""
            SELECT
                local_id,
                rua_cor,
                prateleira_numero
            FROM local_armazenamento
            ORDER BY rua_cor, prateleira_numero
        """)

        todos_locais = cursor.fetchall()

        print("HISTÓRICO DE ENTRADAS:", historico_entrada)
        print("TOTAL DE PEDIDOS:", len(historico_entrada))

    except Exception as erro:
        print(f"Erro ao carregar dados da entrada: {erro}")
        flash(
            f"Erro ao carregar histórico ou locais: {erro}",
            "danger"
        )

    finally:
        if cursor:
            cursor.close()

        if conexao:
            conexao.close()

    return render_template(
        "nova_entrada.html",
        fornecedores=todos_fornecedores,
        produtos=todos_produtos,
        funcionarios=todos_funcionarios,
        historico_entrada=historico_entrada,
        locais=todos_locais
    )


@app.route("/salvar_movimentacao_entrada", methods=["POST"])
def salvar_movimentacao_entrada():
    conexao = None
    cursor = None

    try:
        # Verifica o funcionário autenticado
        funcionario_id = session.get("funcionario_id")

        if not funcionario_id:
            flash("Faça login para registrar uma movimentação.", "warning")
            return redirect(url_for("login"))

        # Dados do pedido
        fornecedor_id = to_int(request.form.get("fornecedor_id"))
        data_hora = request.form.get("data")
        descricao = request.form.get("descricao", "").strip()
        status_pedido = request.form.get("status_pedido", "").strip()
        rfid = request.form.get("rfid", "").strip()

        if not fornecedor_id:
            raise ValueError("Selecione um fornecedor.")

        if not rfid:
            raise ValueError("Informe o RFID da movimentação.")

        if status_pedido.lower() not in ("pendente", "entregue"):
            raise ValueError("Status da movimentação inválido.")

        if data_hora:
            data_hora = data_hora.replace("T", " ")

        # Lê e valida os produtos do formulário
        itens = preparar_itens_entrada(
            request.form.get("itens_json")
        )

        # O pedido pode ter vários locais.
        # Se todos os itens estiverem no mesmo local, registra esse local
        # no cabeçalho. Caso contrário, deixa local_id nulo.
        locais = {item["local_id"] for item in itens}
        local_id_pedido = next(iter(locais)) if len(locais) == 1 else None

        conexao = Database.connect()
        cursor = conexao.cursor()

        quantidades_anteriores = {}
        
        # 1. Cadastra o pedido de entrada
        sql_pedido = """
            INSERT INTO pedido_entrada
            (
                data_hora,
                descricao,
                status_pedido,
                fornecedor_id,
                local_id,
                funcionario_id,
                rfid
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """

        cursor.execute(sql_pedido, (
            data_hora,
            descricao,
            status_pedido,
            fornecedor_id,
            local_id_pedido,
            funcionario_id,
            rfid
        ))

        pedido_entrada_id = cursor.lastrowid

        # 2. Cadastra os itens e, quando entregues, atualiza o estoque
        for item in itens:

            sql_item = """
                INSERT INTO itempedido_entrada
                (
                    preco_custo,
                    quantidade,
                    produto_id,
                    pedido_entrada_id,
                    lote,
                    local_id
                )
                VALUES (%s, %s, %s, %s, %s, %s)
            """

            cursor.execute(sql_item, (
                item["preco_custo"],
                item["quantidade"],
                item["produto_id"],
                pedido_entrada_id,
                item["lote"],
                item["local_id"]
            ))

            # Pedido pendente não movimenta o estoque
            if status_pedido.lower() == "pendente":
                continue

            produto_id = item["produto_id"]

            # Guarda a quantidade total anterior de cada produto
            # apenas uma vez, mesmo que apareça em vários itens.
            if produto_id not in quantidades_anteriores:

                cursor.execute("""
                    SELECT quantidade
                    FROM estoque
                    WHERE produto_id = %s
                    FOR UPDATE
                """, (produto_id,))

                registros = cursor.fetchall()

                quantidades_anteriores[produto_id] = sum(
                    registro[0] for registro in registros
                )

            # Verifica se já existe estoque para o mesmo produto,
            # local e lote.
            sql_buscar_estoque = """
                SELECT estoque_id, quantidade
                FROM estoque
                WHERE produto_id = %s
                  AND local_id = %s
                  AND lote = %s
                LIMIT 1
                FOR UPDATE
            """

            cursor.execute(sql_buscar_estoque, (
                item["produto_id"],
                item["local_id"],
                item["lote"]
            ))

            estoque_existente = cursor.fetchone()

            if estoque_existente:
                estoque_id = estoque_existente[0]
                quantidade_atual = estoque_existente[1]

                nova_quantidade = (
                    quantidade_atual + item["quantidade"]
                )

                sql_atualizar = """
                    UPDATE estoque
                    SET quantidade = %s
                    WHERE estoque_id = %s
                """

                cursor.execute(sql_atualizar, (
                    nova_quantidade,
                    estoque_id
                ))

            else:
                sql_inserir_estoque = """
                    INSERT INTO estoque
                    (produto_id, local_id, lote, quantidade)
                    VALUES (%s, %s, %s, %s)
                """

                cursor.execute(sql_inserir_estoque, (
                    item["produto_id"],
                    item["local_id"],
                    item["lote"],
                    item["quantidade"]
                ))

       
        # Confirma todas as operações juntas
        conexao.commit()

        if status_pedido.lower() == "entregue":

            # Notificações de entrada
            for item in itens:
                produto = Produto.find_by_id(item["produto_id"])
                nome_produto = produto.nome if produto else "Produto"

                notificar_todos(
                    tipo="entrada",
                    titulo="Entrada de produto registrada",
                    mensagem=(
                        f"Foram adicionadas {item['quantidade']} unidades "
                        f"do produto {nome_produto} ao estoque."
                    ),
                    link=url_for("nova_entrada")
                )

            # Verificação dos alertas de estoque
            for produto_id, quantidade_anterior in quantidades_anteriores.items():

                quantidade_atual = Estoque.obter_quantidade_total(produto_id)

                verificar_alertas_estoque(
                    produto_id,
                    quantidade_anterior,
                    quantidade_atual
                )

            flash(
                "Entrada registrada e estoque atualizado com sucesso!",
                "success"
            )

        else:
            flash(
                "Pedido de entrada registrado como pendente!",
                "success"
            )

        return redirect(url_for("nova_entrada"))

    except Exception as e:
        if conexao:
            conexao.rollback()

        flash(f"Erro ao salvar movimentação: {e}", "danger")
        return redirect(url_for("nova_entrada"))

    finally:
        if cursor:
            cursor.close()

        if conexao:
            conexao.close()


@app.route("/editar_entrada/<int:pedido_id>")
def editar_entrada(pedido_id):
    if not session.get("funcionario_id"):
        flash("Faça login para editar um pedido.", "warning")
        return redirect(url_for("login"))

    conexao = None
    cursor = None

    try:
        conexao = Database.connect()
        cursor = conexao.cursor(dictionary=True)

        # Busca os dados gerais do pedido
        cursor.execute("""
            SELECT *
            FROM pedido_entrada
            WHERE pedido_entrada_id = %s
        """, (pedido_id,))

        pedido = cursor.fetchone()

        if not pedido:
            flash("Pedido não encontrado.", "danger")
            return redirect(url_for("nova_entrada"))

        # Busca os produtos e suas localizações
        cursor.execute("""
            SELECT
                i.produto_id,
                p.nome AS nome,
                i.quantidade,
                i.preco_custo,
                i.lote,
                i.local_id,
                l.rua_cor,
                l.prateleira_numero,
                p.RFID AS rfid
            FROM itempedido_entrada i
            INNER JOIN produto p
                ON p.produto_id = i.produto_id
            LEFT JOIN local_armazenamento l
                ON l.local_id = i.local_id
            WHERE i.pedido_entrada_id = %s
        """, (pedido_id,))

        itens_edicao = cursor.fetchall()

        if not itens_edicao:
            itens_edicao = []

        # Prepara a data para o input type="date"
        if pedido["data_hora"]:
            pedido["data_form"] = pedido["data_hora"].strftime("%Y-%m-%d")
        else:
            pedido["data_form"] = ""

        fornecedores = Fornecedor.find_all() or []
        produtos = Produto.find_all() or []
        funcionarios = Funcionario.find_all() or []

        cursor.execute("""
            SELECT local_id, rua_cor, prateleira_numero
            FROM local_armazenamento
            ORDER BY rua_cor, prateleira_numero
        """)

        locais = cursor.fetchall()

        return render_template(
            "nova_entrada.html",
            fornecedores=fornecedores,
            produtos=produtos,
            funcionarios=funcionarios,
            locais=locais,
            historico_entrada=[],
            modo_edicao=True,
            pedido_edicao=pedido,
            itens_edicao=itens_edicao
        )

    except Exception as erro:
        flash(f"Erro ao carregar pedido: {erro}", "danger")
        return redirect(url_for("nova_entrada"))

    finally:
        if cursor:
            cursor.close()

        if conexao:
            conexao.close()
            

@app.route("/editar_saida/<int:pedido_id>")
def editar_saida(pedido_id):

    if not session.get("funcionario_id"):
        flash("Faça login para editar um pedido.", "warning")
        return redirect(url_for("login"))

    conexao = None
    cursor = None

    try:
        conexao = Database.connect()
        cursor = conexao.cursor(dictionary=True)

        # 1. Buscar o pedido
        cursor.execute("""
            SELECT *
            FROM pedido_saida
            WHERE pedido_saida_id = %s
        """, (pedido_id,))

        pedido = cursor.fetchone()

        if not pedido:
            flash("Pedido não encontrado.", "danger")
            return redirect(url_for("nova_saida"))

        # 2. Buscar os produtos do pedido
        cursor.execute("""
            SELECT
                i.produto_id,
                p.nome AS nome,
                i.estoque_id,
                i.quantidade,
                i.preco_venda,
                e.lote,
                l.rua_cor,
                l.prateleira_numero
            FROM itempedido_saida i
            INNER JOIN produto p
                ON p.produto_id = i.produto_id
            LEFT JOIN estoque e
                ON e.estoque_id = i.estoque_id
            LEFT JOIN local_armazenamento l
                ON l.local_id = e.local_id
            WHERE i.pedido_saida_id = %s
        """, (pedido_id,))

        itens_edicao = cursor.fetchall() or []

        # 3. Formatar data
        if pedido["data_hora"]:
            pedido["data_form"] = pedido["data_hora"].strftime("%Y-%m-%d")
        else:
            pedido["data_form"] = ""

        # 4. Buscar clientes, produtos e funcionários
        clientes = Cliente.find_all() or []
        produtos = Produto.find_all() or []
        funcionarios = Funcionario.find_all() or []

        # 5. Buscar estoques disponíveis e os estoques
        # que já pertencem ao pedido em edição
        cursor.execute("""
            SELECT
                e.estoque_id,
                e.produto_id,
                e.lote,
                e.quantidade,
                e.local_id,
                p.nome AS produto_nome,
                p.RFID AS rfid,
                l.rua_cor,
                l.prateleira_numero
            FROM estoque e
            INNER JOIN produto p
                ON p.produto_id = e.produto_id
            LEFT JOIN local_armazenamento l
                ON l.local_id = e.local_id
            WHERE e.quantidade > 0
               OR e.estoque_id IN (
                    SELECT estoque_id
                    FROM itempedido_saida
                    WHERE pedido_saida_id = %s
               )
            ORDER BY p.nome, e.lote
        """, (pedido_id,))

        estoques = cursor.fetchall() or []
        
        print("MODO DE EDIÇÃO:", True)
        print("PEDIDO:", pedido["pedido_saida_id"])
        print("VARIÁVEL MODO:", modo_edicao if "modo_edicao" in locals() else "não definida")

        # 6. Abrir a tela em modo de edição
        return render_template(
            "nova_saida.html",
            cliente=clientes,
            produtos=produtos,
            funcionarios=funcionarios,
            estoques=estoques,
            pedido_saida=[],
            modo_edicao=True,
            pedido_edicao=pedido,
            itens_edicao=itens_edicao
        )

    except Exception as erro:
        flash(f"Erro ao carregar pedido: {erro}", "danger")
        return redirect(url_for("nova_saida"))

    finally:
        if cursor:
            cursor.close()

        if conexao:
            conexao.close()

@app.route("/salvar_edicao_entrada/<int:pedido_id>", methods=["POST"])
def salvar_edicao_entrada(pedido_id):
    conexao = None
    cursor = None

    try:
        if not session.get("funcionario_id"):
            flash("Faça login para editar um pedido.", "warning")
            return redirect(url_for("login"))

        fornecedor_id = to_int(request.form.get("fornecedor_id"))
        data_hora = request.form.get("data")
        descricao = request.form.get("descricao", "").strip()
        status_novo = request.form.get("status_pedido", "").strip()
        rfid = request.form.get("rfid", "").strip()

        if not fornecedor_id:
            raise ValueError("Selecione um fornecedor.")

        if not data_hora:
            raise ValueError("Informe a data de entrada.")

        if not rfid:
            raise ValueError("Informe o RFID do pedido.")

        if status_novo.lower() not in ("pendente", "entregue"):
            raise ValueError("Status inválido.")

        itens_novos = preparar_itens_entrada(
            request.form.get("itens_json")
        )

        if not itens_novos:
            raise ValueError("Adicione pelo menos um produto.")

        # Verifica os dados dos novos itens
        for item in itens_novos:
            if not item.get("local_id"):
                raise ValueError("Todos os produtos precisam de localização.")

            if not item.get("lote"):
                raise ValueError("Todos os produtos precisam de lote.")

        locais = {item["local_id"] for item in itens_novos}
        local_id_pedido = next(iter(locais)) if len(locais) == 1 else None

        conexao = Database.connect()
        cursor = conexao.cursor()

        # 1. Bloqueia o pedido
        cursor.execute("""
            SELECT status_pedido
            FROM pedido_entrada
            WHERE pedido_entrada_id = %s
            FOR UPDATE
        """, (pedido_id,))

        pedido = cursor.fetchone()

        if not pedido:
            raise ValueError("Pedido não encontrado.")

        status_anterior = str(pedido[0]).strip().lower()

        # 2. Busca os itens antigos
        cursor.execute("""
            SELECT produto_id, quantidade, lote, local_id
            FROM itempedido_entrada
            WHERE pedido_entrada_id = %s
        """, (pedido_id,))

        itens_antigos = cursor.fetchall()

        # 3. Reverte a movimentação antiga, se estava entregue
        if status_anterior == "entregue":

            for produto_id, quantidade, lote, local_id in itens_antigos:

                if lote is None or local_id is None:
                    raise ValueError(
                        f"O produto {produto_id} não possui lote ou "
                        "localização. Corrija os dados antes de editar."
                    )

                cursor.execute("""
                    SELECT estoque_id, quantidade
                    FROM estoque
                    WHERE produto_id = %s
                      AND local_id = %s
                      AND lote = %s
                    ORDER BY estoque_id
                    FOR UPDATE
                """, (produto_id, local_id, lote))

                registros = cursor.fetchall()

                disponivel = sum(
                    int(registro[1] or 0) for registro in registros
                )

                if disponivel < quantidade:
                    raise ValueError(
                        f"Estoque insuficiente para reverter a entrada "
                        f"do produto {produto_id}, lote {lote}. "
                        "Verifique as saídas realizadas depois dessa entrada."
                    )

                restante = int(quantidade)

                for estoque_id, quantidade_atual in registros:
                    if restante <= 0:
                        break

                    retirar = min(restante, int(quantidade_atual or 0))

                    cursor.execute("""
                        UPDATE estoque
                        SET quantidade = quantidade - %s
                        WHERE estoque_id = %s
                    """, (retirar, estoque_id))

                    restante -= retirar

        # 4. Exclui os itens antigos
        cursor.execute("""
            DELETE FROM itempedido_entrada
            WHERE pedido_entrada_id = %s
        """, (pedido_id,))

        # 5. Atualiza os dados gerais do pedido
        cursor.execute("""
            UPDATE pedido_entrada
            SET data_hora = %s,
                descricao = %s,
                status_pedido = %s,
                fornecedor_id = %s,
                local_id = %s,
                rfid = %s
            WHERE pedido_entrada_id = %s
        """, (
            data_hora,
            descricao,
            status_novo,
            fornecedor_id,
            local_id_pedido,
            rfid,
            pedido_id
        ))

        # 6. Insere os novos itens e atualiza o estoque
        for item in itens_novos:

            cursor.execute("""
                INSERT INTO itempedido_entrada
                (
                    preco_custo,
                    quantidade,
                    produto_id,
                    pedido_entrada_id,
                    lote,
                    local_id
                )
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (
                item["preco_custo"],
                item["quantidade"],
                item["produto_id"],
                pedido_id,
                item["lote"],
                item["local_id"]
            ))

            if status_novo.lower() != "entregue":
                continue

            # Busca o estoque correspondente
            cursor.execute("""
                SELECT estoque_id, quantidade
                FROM estoque
                WHERE produto_id = %s
                  AND local_id = %s
                  AND lote = %s
                ORDER BY estoque_id
                FOR UPDATE
            """, (
                item["produto_id"],
                item["local_id"],
                item["lote"]
            ))

            estoque = cursor.fetchone()

            if estoque:
                cursor.execute("""
                    UPDATE estoque
                    SET quantidade = quantidade + %s
                    WHERE estoque_id = %s
                """, (
                    item["quantidade"],
                    estoque[0]
                ))

            else:
                cursor.execute("""
                    INSERT INTO estoque
                    (produto_id, local_id, lote, quantidade)
                    VALUES (%s, %s, %s, %s)
                """, (
                    item["produto_id"],
                    item["local_id"],
                    item["lote"],
                    item["quantidade"]
                ))

        # 7. Confirma tudo junto
        conexao.commit()

        flash(
            f"Pedido #{pedido_id} atualizado com sucesso!",
            "success"
        )

        return redirect(url_for("nova_entrada"))

    except Exception as erro:
        if conexao:
            conexao.rollback()

        flash(f"Erro ao editar pedido: {erro}", "danger")

        return redirect(url_for("editar_entrada", pedido_id=pedido_id))

    finally:
        if cursor:
            cursor.close()

        if conexao:
            conexao.close()

@app.route("/excluir_entrada/<int:pedido_id>", methods=["POST"])
def excluir_entrada(pedido_id):
    conexao = None
    cursor = None

    try:
        if not session.get("funcionario_id"):
            flash("Faça login para excluir um pedido.", "warning")
            return redirect(url_for("login"))

        conexao = Database.connect()
        cursor = conexao.cursor()

        # 1. Busca o pedido e bloqueia sua alteração durante a operação
        cursor.execute("""
            SELECT status_pedido
            FROM pedido_entrada
            WHERE pedido_entrada_id = %s
            FOR UPDATE
        """, (pedido_id,))

        pedido = cursor.fetchone()

        if not pedido:
            raise ValueError("Pedido de entrada não encontrado.")

        status = str(pedido[0]).strip().lower()

        # 2. Busca os produtos associados ao pedido
        cursor.execute("""
            SELECT produto_id, quantidade, lote, local_id
            FROM itempedido_entrada
            WHERE pedido_entrada_id = %s
        """, (pedido_id,))

        itens = cursor.fetchall()

        # 3. Se o pedido foi entregue, precisa retirar
        # suas quantidades do estoque antes de excluí-lo.
        if status == "entregue":

            for item in itens:
                produto_id = item[0]
                quantidade_pedido = item[1]
                lote = item[2]
                local_id = item[3]

                if not lote or not local_id:
                    raise ValueError(
                        "Não é possível excluir este pedido com segurança: "
                        "um dos produtos não possui lote ou localização registrada."
                    )

                # Bloqueia os registros de estoque correspondentes
                cursor.execute("""
                    SELECT estoque_id, quantidade
                    FROM estoque
                    WHERE produto_id = %s
                      AND local_id = %s
                      AND lote = %s
                    ORDER BY estoque_id
                    FOR UPDATE
                """, (produto_id, local_id, lote))

                registros_estoque = cursor.fetchall()

                quantidade_disponivel = sum(
                    registro[1] for registro in registros_estoque
                )

                if quantidade_disponivel < quantidade_pedido:
                    raise ValueError(
                        f"Não é possível excluir o pedido: o produto "
                        f"{produto_id}, lote {lote}, não possui quantidade "
                        f"suficiente no estoque para desfazer esta entrada."
                    )

                # Retira a quantidade correspondente ao pedido
                restante = quantidade_pedido

                for estoque_id, quantidade_atual in registros_estoque:
                    if restante <= 0:
                        break

                    retirar = min(restante, quantidade_atual)
                    nova_quantidade = quantidade_atual - retirar

                    if nova_quantidade == 0:
                        cursor.execute("""
                            DELETE FROM estoque
                            WHERE estoque_id = %s
                        """, (estoque_id,))
                    else:
                        cursor.execute("""
                            UPDATE estoque
                            SET quantidade = %s
                            WHERE estoque_id = %s
                        """, (nova_quantidade, estoque_id))

                    restante -= retirar

        # 4. Exclui os itens do pedido
        cursor.execute("""
            DELETE FROM itempedido_entrada
            WHERE pedido_entrada_id = %s
        """, (pedido_id,))

        # 5. Exclui o cabeçalho do pedido
        cursor.execute("""
            DELETE FROM pedido_entrada
            WHERE pedido_entrada_id = %s
        """, (pedido_id,))

        conexao.commit()

        flash("Pedido de entrada excluído com sucesso!", "success")

    except Exception as erro:
        if conexao:
            conexao.rollback()

        flash(f"Erro ao excluir pedido: {erro}", "danger")

    finally:
        if cursor:
            cursor.close()

        if conexao:
            conexao.close()

    return redirect(url_for("nova_entrada"))


@app.route('/api/produto-por-lote', methods=['GET'])
def produto_por_lote():
    lote = request.args.get('lote', '').strip()

    if not lote:
        return jsonify({
            'encontrado': False,
            'mensagem': 'Informe o número do lote.'
        }), 400

    conexao = None
    cursor = None

    try:
        conexao = Database.connect()
        cursor = conexao.cursor(dictionary=True)

        sql = """
            SELECT produto_id, nome, RFID, lote
            FROM produto
            WHERE lote = %s
        """

        cursor.execute(sql, (lote,))
        produtos = cursor.fetchall()

        if len(produtos) == 0:
            return jsonify({
                'encontrado': False,
                'mensagem': 'Nenhum produto encontrado com esse lote.'
            }), 404

        if len(produtos) > 1:
            return jsonify({
                'encontrado': False,
                'mensagem': 'Mais de um produto possui esse lote. Verifique o cadastro.'
            }), 409

        produto = produtos[0]

        return jsonify({
            'encontrado': True,
            'produto_id': produto['produto_id'],
            'nome': produto['nome'],
            'rfid': produto['RFID'] or '',
            'lote': produto['lote']
        })

    except Exception as erro:
        print(f'Erro ao consultar produto pelo lote: {erro}')

        return jsonify({
            'encontrado': False,
            'mensagem': 'Erro ao consultar o produto.'
        }), 500

    finally:
        if cursor:
            cursor.close()

        if conexao:
            conexao.close()

# ---  saída  ---
@app.route("/pedidos/nova-saida")
def nova_saida():
    todos_clientes = Cliente.find_all() or []
    todos_produtos = Produto.find_all() or []
    todos_funcionarios = Funcionario.find_all() or []
    historico_saidas = []
    conexao = None
    cursor = None
    todos_estoques = []

    try:
        conexao = Database.connect()
        cursor = conexao.cursor(dictionary=True)

        cursor.execute("""
            SELECT
                e.estoque_id,
                e.produto_id,
                e.lote,
                e.quantidade,
                e.local_id,
                p.nome AS produto_nome,
                p.RFID AS rfid,
                l.rua_cor,
                l.prateleira_numero
            FROM estoque e
            INNER JOIN produto p
                ON p.produto_id = e.produto_id
            LEFT JOIN local_armazenamento l
                ON l.local_id = e.local_id
            WHERE e.quantidade > 0
            ORDER BY p.nome, e.lote
        """)

        todos_estoques = cursor.fetchall()
        
        cursor.execute("""
            SELECT
                ps.pedido_saida_id,
                ps.data_hora,
                ps.status_pedido,
                ps.descricao,
                ps.rfid,
                c.nome AS cliente,
                GROUP_CONCAT(
                    DISTINCT p.nome
                    ORDER BY p.nome
                    SEPARATOR ', '
                ) AS produtos,
                GROUP_CONCAT(
                    DISTINCT COALESCE(e.lote, 'Sem lote')
                    ORDER BY e.lote
                    SEPARATOR ', '
                ) AS lotes,
                COALESCE(
                    SUM(ips.quantidade * ips.preco_venda),
                    0
                ) AS valor_total

            FROM pedido_saida ps

            LEFT JOIN cliente c
                ON c.cliente_id = ps.cliente_id

            LEFT JOIN itempedido_saida ips
                ON ips.pedido_saida_id = ps.pedido_saida_id

            LEFT JOIN produto p
                ON p.produto_id = ips.produto_id

            LEFT JOIN estoque e
                ON e.estoque_id = ips.estoque_id

            GROUP BY
                ps.pedido_saida_id,
                ps.data_hora,
                ps.status_pedido,
                ps.descricao,
                ps.rfid,
                c.nome

            ORDER BY ps.data_hora DESC, ps.pedido_saida_id DESC
        """)

        historico_saidas = cursor.fetchall()

    except Exception as erro:
        print(f"Erro ao carregar estoques para saída: {erro}")
        flash("Não foi possível carregar os estoques.", "danger")

    finally:
        if cursor:
            cursor.close()
        if conexao:
            conexao.close()

    return render_template(
        "nova_saida.html",
        cliente=todos_clientes,
        produtos=todos_produtos,
        funcionarios=todos_funcionarios,
        pedido_saida=historico_saidas,
        estoques=todos_estoques
    )

@app.route("/salvar_movimentacao_saida", methods=["POST"])
def salvar_movimentacao_saida():
    conexao = None
    cursor = None

    try:
        # 1. Funcionário autenticado
        funcionario_id = session.get("funcionario_id")

        if not funcionario_id:
            flash("Faça login para registrar uma saída.", "warning")
            return redirect(url_for("login"))

        # 2. Dados do cabeçalho
        data_hora = request.form.get("data", "").strip()
        cliente_id = to_int(request.form.get("cliente_id"))
        status_pedido = request.form.get("status_pedido", "").strip().lower()
        descricao = request.form.get("descricao", "").strip()
        rfid = request.form.get("rfid", "").strip()

        # 3. Validações do cabeçalho
        if not data_hora:
            raise ValueError("Informe a data da saída.")

        # Caso o formulário envie somente a data
        if len(data_hora) == 10:
            data_hora += " 00:00:00"
        else:
            data_hora = data_hora.replace("T", " ")

        if not cliente_id or cliente_id <= 0:
            raise ValueError("Selecione um cliente válido.")

        if status_pedido not in ("pendente", "finalizado"):
            raise ValueError("Status da saída inválido.")

        if not rfid:
            raise ValueError("Informe o código RFID.")

        # 4. Prepara os vários produtos enviados pelo formulário
        itens = preparar_itens_saida(
            request.form.get("itens_json")
        )
      
    
        # 5. Abre a conexão
        conexao = Database.connect()
        cursor = conexao.cursor()

        # Confere se o cliente existe
        cursor.execute("""
            SELECT cliente_id
            FROM cliente
            WHERE cliente_id = %s
        """, (cliente_id,))

        if not cursor.fetchone():
            raise ValueError("O cliente selecionado não foi encontrado.")

        # Guarda os estoques e as localizações dos itens
        estoques_validos = {}
        locais_utilizados = set()

        # 6. Bloqueia e valida cada estoque selecionado
        for item in sorted(itens, key=lambda x: x["estoque_id"]):

            cursor.execute("""
                SELECT
                    estoque_id,
                    produto_id,
                    quantidade,
                    local_id
                FROM estoque
                WHERE estoque_id = %s
                FOR UPDATE
            """, (item["estoque_id"],))

            estoque = cursor.fetchone()

            if not estoque:
                raise ValueError(
                    f"O estoque {item['estoque_id']} não foi encontrado."
                )

            estoque_id_banco = estoque[0]
            produto_id_estoque = estoque[1]
            quantidade_atual = estoque[2]
            local_id = estoque[3]

            # Confere se o produto pertence ao estoque selecionado
            if item["produto_id"] != produto_id_estoque:
                raise ValueError(
                    "Um dos produtos não corresponde ao estoque selecionado."
                )

            # Verifica disponibilidade nas saídas finalizadas
            if status_pedido == "finalizado":
                if quantidade_atual < item["quantidade"]:
                    raise ValueError(
                        f"Estoque insuficiente para o produto "
                        f"ID {item['produto_id']}. "
                        f"Disponível: {quantidade_atual} unidades."
                    )

            estoques_validos[estoque_id_banco] = {
                "produto_id": produto_id_estoque,
                "quantidade": quantidade_atual,
                "local_id": local_id
            }

            if local_id is not None:
                locais_utilizados.add(local_id)

        # 7. Guarda o estoque total anterior de cada produto
        quantidades_anteriores = {}

        if status_pedido == "finalizado":

            produtos_unicos = set(
                item["produto_id"] for item in itens
            )

            for produto_id in produtos_unicos:
                cursor.execute("""
                    SELECT quantidade
                    FROM estoque
                    WHERE produto_id = %s
                    FOR UPDATE
                """, (produto_id,))

                registros = cursor.fetchall()

                quantidades_anteriores[produto_id] = sum(
                    registro[0] for registro in registros
                )

        # 8. Define os campos gerais do pedido
        # Se houver vários estoques, o cabeçalho não representa
        # um estoque específico. Cada item guardará seu próprio estoque_id.
        estoque_id_pedido = (
            itens[0]["estoque_id"] if len(itens) == 1 else None
        )

        local_id_pedido = (
            next(iter(locais_utilizados))
            if len(locais_utilizados) == 1
            else None
        )

        # 9. Registra o cabeçalho do pedido
        cursor.execute("""
            INSERT INTO pedido_saida
            (
                data_hora,
                status_pedido,
                descricao,
                rfid,
                cliente_id,
                local_id,
                estoque_id,
                funcionario_id
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            data_hora,
            status_pedido,
            descricao,
            rfid,
            cliente_id,
            local_id_pedido,
            estoque_id_pedido,
            funcionario_id
        ))

        pedido_saida_id = cursor.lastrowid

        # 10. Registra cada produto do pedido
        for item in itens:

            cursor.execute("""
                INSERT INTO itempedido_saida
                (
                    quantidade,
                    preco_venda,
                    produto_id,
                    pedido_saida_id,
                    estoque_id
                )
                VALUES (%s, %s, %s, %s, %s)
            """, (
                item["quantidade"],
                item["preco_venda"],
                item["produto_id"],
                pedido_saida_id,
                item["estoque_id"]
            ))

            # 11. Desconta do estoque somente se estiver finalizado
            if status_pedido == "finalizado":

                nova_quantidade = (
                    estoques_validos[item["estoque_id"]]["quantidade"]
                    - item["quantidade"]
                )

                cursor.execute("""
                    UPDATE estoque
                    SET quantidade = %s
                    WHERE estoque_id = %s
                """, (
                    nova_quantidade,
                    item["estoque_id"]
                ))

                # Atualiza o valor guardado para o caso de
                # outro item utilizar o mesmo estoque.
                estoques_validos[item["estoque_id"]]["quantidade"] = (
                    nova_quantidade
                )

        # 12. Confirma todas as operações
        conexao.commit()

        # 13. Notificações e alertas após a confirmação
        if status_pedido == "finalizado":

            for produto_id in set(
                item["produto_id"] for item in itens
            ):
                try:
                    produto = Produto.find_by_id(produto_id)
                    nome_produto = produto.nome if produto else "Produto"

                    quantidade_saida = sum(
                        item["quantidade"]
                        for item in itens
                        if item["produto_id"] == produto_id
                    )

                    notificar_todos(
                        tipo="saida",
                        titulo="Saída de produto registrada",
                        mensagem=(
                            f"Foram retiradas {quantidade_saida} unidades "
                            f"do produto {nome_produto} do estoque."
                        ),
                        link=url_for("nova_saida")
                    )

                    quantidade_total_atual = (
                        Estoque.obter_quantidade_total(produto_id)
                    )

                    verificar_alertas_estoque(
                        produto_id,
                        quantidades_anteriores[produto_id],
                        quantidade_total_atual
                    )

                except Exception as erro_notificacao:
                    print(
                        "Erro ao gerar notificação ou alerta: "
                        f"{erro_notificacao}"
                    )

            flash(
                "Pedido de saída finalizado e estoque atualizado com sucesso!",
                "success"
            )

        else:
            flash(
                "Pedido de saída registrado como pendente!",
                "success"
            )

        return redirect(url_for("nova_saida"))

    except Exception as e:
        if conexao:
            conexao.rollback()

        flash(
            f"Erro ao salvar movimentação de saída: {e}",
            "danger"
        )

        return redirect(url_for("nova_saida"))

    finally:
        if cursor:
            cursor.close()

        if conexao:
            conexao.close()
            

@app.route("/atualizar_saida/<int:pedido_id>", methods=["POST"])
def atualizar_saida(pedido_id):
    conexao = None
    cursor = None

    try:
        # 1. Funcionário autenticado
        funcionario_id = session.get("funcionario_id")

        if not funcionario_id:
            flash("Faça login para atualizar uma saída.", "warning")
            return redirect(url_for("login"))

        # 2. Dados do cabeçalho
        data_hora = request.form.get("data", "").strip()
        cliente_id = to_int(request.form.get("cliente_id"))
        status_pedido = request.form.get(
            "status_pedido", ""
        ).strip().lower()
        descricao = request.form.get("descricao", "").strip()
        rfid = request.form.get("rfid", "").strip()

        if not data_hora:
            raise ValueError("Informe a data da saída.")

        if len(data_hora) == 10:
            data_hora += " 00:00:00"
        else:
            data_hora = data_hora.replace("T", " ")

        if not cliente_id or cliente_id <= 0:
            raise ValueError("Selecione um cliente válido.")

        if status_pedido not in ("pendente", "finalizado"):
            raise ValueError("Status da saída inválido.")

        if not rfid:
            raise ValueError("Informe o código RFID.")

        # 3. Prepara os novos itens
        itens = preparar_itens_saida(
            request.form.get("itens_json")
        )

        # 4. Conexão com o banco
        conexao = Database.connect()
        cursor = conexao.cursor()

        # 5. Busca e bloqueia o pedido existente
        cursor.execute("""
            SELECT pedido_saida_id, status_pedido
            FROM pedido_saida
            WHERE pedido_saida_id = %s
            FOR UPDATE
        """, (pedido_id,))

        pedido_antigo = cursor.fetchone()

        if not pedido_antigo:
            raise ValueError("Pedido de saída não encontrado.")

        status_antigo = pedido_antigo[1].strip().lower()

        # 6. Confere se o cliente existe
        cursor.execute("""
            SELECT cliente_id
            FROM cliente
            WHERE cliente_id = %s
        """, (cliente_id,))

        if not cursor.fetchone():
            raise ValueError("O cliente selecionado não foi encontrado.")

        # 7. Busca os itens antigos
        cursor.execute("""
            SELECT estoque_id, produto_id, quantidade
            FROM itempedido_saida
            WHERE pedido_saida_id = %s
            FOR UPDATE
        """, (pedido_id,))

        itens_antigos = cursor.fetchall()

        # 8. Guarda a quantidade total anterior de cada produto
        produtos_monitorados = (
            {item[1] for item in itens_antigos}
            | {item["produto_id"] for item in itens}
        )

        quantidades_anteriores = {}

        for produto_id in produtos_monitorados:
            cursor.execute("""
                SELECT COALESCE(SUM(quantidade), 0)
                FROM estoque
                WHERE produto_id = %s
            """, (produto_id,))

            quantidades_anteriores[produto_id] = cursor.fetchone()[0]

        # 9. Se o pedido antigo estava finalizado,
        # devolve os produtos ao estoque.
        if status_antigo == "finalizado":

            # Agrupa as quantidades antigas por estoque
            quantidades_devolver = {}

            for estoque_id, produto_id, quantidade in itens_antigos:
                quantidades_devolver[estoque_id] = (
                    quantidades_devolver.get(estoque_id, 0)
                    + quantidade
                )

            for estoque_id in sorted(quantidades_devolver):

                cursor.execute("""
                    SELECT estoque_id
                    FROM estoque
                    WHERE estoque_id = %s
                    FOR UPDATE
                """, (estoque_id,))

                if not cursor.fetchone():
                    raise ValueError(
                        f"O estoque {estoque_id} dos itens antigos "
                        "não foi encontrado."
                    )

                cursor.execute("""
                    UPDATE estoque
                    SET quantidade = quantidade + %s
                    WHERE estoque_id = %s
                """, (
                    quantidades_devolver[estoque_id],
                    estoque_id
                ))

        # 10. Valida os novos estoques
        estoques_validos = {}
        locais_utilizados = set()
        quantidades_novas = {}

        # Soma a quantidade necessária por estoque.
        # Isso também evita validar itens repetidos separadamente.
        for item in itens:
            estoque_id = item["estoque_id"]

            quantidades_novas[estoque_id] = (
                quantidades_novas.get(estoque_id, 0)
                + item["quantidade"]
            )

        for estoque_id in sorted(quantidades_novas):

            cursor.execute("""
                SELECT
                    estoque_id,
                    produto_id,
                    quantidade,
                    local_id
                FROM estoque
                WHERE estoque_id = %s
                FOR UPDATE
            """, (estoque_id,))

            estoque = cursor.fetchone()

            if not estoque:
                raise ValueError(
                    f"O estoque {estoque_id} não foi encontrado."
                )

            estoques_validos[estoque_id] = {
                "produto_id": estoque[1],
                "quantidade": estoque[2],
                "local_id": estoque[3]
            }

        # Confere se cada produto corresponde ao estoque selecionado
        for item in itens:

            estoque = estoques_validos[item["estoque_id"]]

            if item["produto_id"] != estoque["produto_id"]:
                raise ValueError(
                    "Um dos produtos não corresponde ao estoque selecionado."
                )

            if estoque["local_id"] is not None:
                locais_utilizados.add(estoque["local_id"])

        # Verifica a disponibilidade depois da devolução dos itens antigos
        if status_pedido == "finalizado":

            for estoque_id, quantidade_necessaria in quantidades_novas.items():

                quantidade_disponivel = (
                    estoques_validos[estoque_id]["quantidade"]
                )

                if quantidade_disponivel < quantidade_necessaria:
                    raise ValueError(
                        f"Estoque insuficiente para o estoque "
                        f"ID {estoque_id}. Disponível: "
                        f"{quantidade_disponivel} unidades."
                    )

        # 11. Define os campos gerais do pedido
        estoque_id_pedido = (
            itens[0]["estoque_id"]
            if len({item["estoque_id"] for item in itens}) == 1
            else None
        )

        local_id_pedido = (
            next(iter(locais_utilizados))
            if len(locais_utilizados) == 1
            else None
        )

        # 12. Atualiza o cabeçalho do pedido existente
        cursor.execute("""
            UPDATE pedido_saida
            SET
                data_hora = %s,
                status_pedido = %s,
                descricao = %s,
                rfid = %s,
                cliente_id = %s,
                local_id = %s,
                estoque_id = %s,
                funcionario_id = %s
            WHERE pedido_saida_id = %s
        """, (
            data_hora,
            status_pedido,
            descricao,
            rfid,
            cliente_id,
            local_id_pedido,
            estoque_id_pedido,
            funcionario_id,
            pedido_id
        ))

        # 13. Exclui os itens antigos
        cursor.execute("""
            DELETE FROM itempedido_saida
            WHERE pedido_saida_id = %s
        """, (pedido_id,))

        # 14. Cadastra os novos itens
        for item in itens:

            cursor.execute("""
                INSERT INTO itempedido_saida
                (
                    quantidade,
                    preco_venda,
                    produto_id,
                    pedido_saida_id,
                    estoque_id
                )
                VALUES (%s, %s, %s, %s, %s)
            """, (
                item["quantidade"],
                item["preco_venda"],
                item["produto_id"],
                pedido_id,
                item["estoque_id"]
            ))

        # 15. Dá baixa no estoque se o novo pedido estiver finalizado
        if status_pedido == "finalizado":

            for estoque_id, quantidade in quantidades_novas.items():

                nova_quantidade = (
                    estoques_validos[estoque_id]["quantidade"]
                    - quantidade
                )

                cursor.execute("""
                    UPDATE estoque
                    SET quantidade = %s
                    WHERE estoque_id = %s
                """, (
                    nova_quantidade,
                    estoque_id
                ))

        # 16. Confirma todas as operações
        conexao.commit()

        # 17. Notificações e alertas após a confirmação
        if status_pedido == "finalizado":

            for produto_id in produtos_monitorados:
                try:
                    produto = Produto.find_by_id(produto_id)
                    nome_produto = produto.nome if produto else "Produto"

                    quantidade_saida = sum(
                        item["quantidade"]
                        for item in itens
                        if item["produto_id"] == produto_id
                    )

                    quantidade_total_atual = (
                        Estoque.obter_quantidade_total(produto_id)
                    )

                    if quantidade_saida > 0:
                        notificar_todos(
                            tipo="saida",
                            titulo="Saída de produto atualizada",
                            mensagem=(
                                f"Foram retiradas {quantidade_saida} "
                                f"unidades do produto {nome_produto} "
                                "do estoque."
                            ),
                            link=url_for("nova_saida")
                        )

                    verificar_alertas_estoque(
                        produto_id,
                        quantidades_anteriores[produto_id],
                        quantidade_total_atual
                    )

                except Exception as erro_notificacao:
                    print(
                        "Erro ao gerar notificação ou alerta: "
                        f"{erro_notificacao}"
                    )

        if status_pedido == "finalizado":
            flash(
                "Pedido de saída atualizado e estoque ajustado com sucesso!",
                "success"
            )
        else:
            flash(
                "Pedido de saída atualizado como pendente!",
                "success"
            )

        return redirect(url_for("nova_saida"))

    except Exception as e:
        if conexao:
            conexao.rollback()

        flash(
            f"Erro ao atualizar movimentação de saída: {e}",
            "danger"
        )

        return redirect(url_for("nova_saida"))

    finally:
        if cursor:
            cursor.close()

        if conexao:
            conexao.close()            

@app.route("/excluir_saida/<int:pedido_id>", methods=["POST"])
def excluir_saida(pedido_id):
    conexao = None
    cursor = None

    try:
        if not session.get("funcionario_id"):
            flash("Faça login para excluir um pedido.", "warning")
            return redirect(url_for("login"))

        conexao = Database.connect()
        cursor = conexao.cursor(dictionary=True)

        # Busca o pedido
        cursor.execute("""
            SELECT pedido_saida_id, status_pedido
            FROM pedido_saida
            WHERE pedido_saida_id = %s
            FOR UPDATE
        """, (pedido_id,))

        pedido = cursor.fetchone()

        if not pedido:
            flash("Pedido de saída não encontrado.", "danger")
            return redirect(url_for("nova_saida"))

        # Busca os itens do pedido
        cursor.execute("""
            SELECT estoque_id, quantidade
            FROM itempedido_saida
            WHERE pedido_saida_id = %s
        """, (pedido_id,))

        itens = cursor.fetchall()

        # Se o pedido foi finalizado, devolve os produtos ao estoque
        if pedido["status_pedido"].lower() == "finalizado":

            for item in itens:
                cursor.execute("""
                    UPDATE estoque
                    SET quantidade = quantidade + %s
                    WHERE estoque_id = %s
                """, (
                    item["quantidade"],
                    item["estoque_id"]
                ))

        # Exclui primeiro os itens
        cursor.execute("""
            DELETE FROM itempedido_saida
            WHERE pedido_saida_id = %s
        """, (pedido_id,))

        # Depois exclui o pedido
        cursor.execute("""
            DELETE FROM pedido_saida
            WHERE pedido_saida_id = %s
        """, (pedido_id,))

        conexao.commit()

        flash("Pedido de saída excluído com sucesso!", "success")

    except Exception as erro:
        if conexao:
            conexao.rollback()

        print("Erro ao excluir saída:", erro)
        flash("Erro ao excluir o pedido de saída.", "danger")

    finally:
        if cursor:
            cursor.close()

        if conexao:
            conexao.close()

    return redirect(url_for("nova_saida"))
            

def verificar_alertas_estoque(produto_id, quantidade_anterior, quantidade_atual):
    try:
        produto = Produto.find_by_id(produto_id)

        if not produto:
            return

        minimo = produto.estoque_minimo or 0
        maximo = Estoque.obter_limite_maximo(produto_id)

        nome = produto.nome

        # ESTOQUE ZERADO
        if quantidade_anterior > 0 and quantidade_atual == 0:

            notificar_todos(
                tipo="estoque_zerado",
                titulo="Estoque zerado!",
                mensagem=f"O produto {nome} está sem unidades disponíveis."
            )

        # ESTOQUE BAIXO
        elif (
            (quantidade_anterior > minimo and quantidade_atual <= minimo)
            or
            (quantidade_anterior == 0 and 0 < quantidade_atual <= minimo)
        ):

            notificar_todos(
                tipo="estoque_baixo",
                titulo="Estoque baixo!",
                mensagem=(
                    f"O produto {nome} está com apenas "
                    f"{quantidade_atual} unidades. "
                    f"Estoque mínimo: {minimo}."
                )
            )

        # LIMITE MÁXIMO
        if (
            maximo is not None
            and quantidade_anterior < maximo
            and quantidade_atual >= maximo
        ):

            notificar_todos(
                tipo="estoque_maximo",
                titulo="Limite máximo de estoque atingido!",
                mensagem=(
                    f"O produto {nome} atingiu {quantidade_atual} unidades. "
                    f"Capacidade máxima: {maximo}."
                )
            )

    except Exception as erro:
        print(f"Erro ao verificar alertas do estoque: {erro}")



# --- ROTAS ESTOQUE ---
@app.route('/estoque')
def estoque():
    produtos = []
    lote = request.args.get('lote_busca', '').strip()
    
    if lote:
        resultado_busca = Produto.find_by_field('lote', lote)

        if not resultado_busca:
            flash("Lote não encontrado!", "warning")
        elif isinstance(resultado_busca, dict):
            produtos = [resultado_busca]
        elif isinstance(resultado_busca, list):
            produtos = resultado_busca
    else:
        todos_dados = Produto.find_all()
        if todos_dados:
            produtos = todos_dados

    return render_template("estoque.html", produtos=produtos)

@app.route('/movimentar_estoque', methods=['POST'])
def movimentar_estoque():
    produto_id = request.form.get('produto_id')
    quantidade_mov = int(request.form.get('quantidade_movimentada', 0))
    acao = request.form.get('acao')
    lote_informado = request.form.get('lote', '').strip()

    dados = Produto.find_by_id(produto_id)
    if not dados:
        return "Produto não encontrado", 404

    if acao == 'saida' and dados ['quantidade'] < quantidade_mov:
        flash("Estoque insuficiente!", "danger")
        return redirect(url_for('estoque'))

    p = Produto()
    for campo in p.fields:
        setattr(p, campo, dados.get(campo))

    if acao == 'entrada':
        p.quantidade += quantidade_mov
    elif acao == 'saida':
        p.quantidade -= quantidade_mov
    p.update(produto_id)
    
    # Verifica se alguma condição de estoque gerou alerta
    resultado_estoque = verificar_estoque(1)

    novo_movimento = Estoque(
        quantidade=quantidade_mov,
        produto_id=produto_id,
        lote=lote_informado
    )
    novo_movimento.insert()
    
    flash("Estoque atualizado com sucesso!", "success")
    return redirect(url_for('estoque', lote_busca=dados['lote']))


# --- ROTAS DE PRODUTOS ---
@app.route('/produtos')
def listar_produtos():
    produtos = Produto.find_all() 
    return render_template('formulario_produto.html', produtos=produtos)

@app.route('/cadastro_produto', methods=['GET'])
def cadastro_produto():
    conexao = None
    cursor = None

    try:
        conexao = Database.connect()
        cursor = conexao.cursor(dictionary=True)

        cursor.execute("""
            SELECT local_id, rua_cor, prateleira_numero
            FROM local_armazenamento
            ORDER BY rua_cor, prateleira_numero
        """)

        locais = cursor.fetchall()

        return render_template(
            'formulario_produto.html',
            locais=locais
        )

    except Exception as e:
        print(f"Erro ao carregar locais: {e}")
        flash("Erro ao carregar os locais de armazenamento.", "erro")
        return render_template('formulario_produto.html', locais=[])

    finally:
        if cursor:
            cursor.close()
        if conexao:
            conexao.close()


@app.route('/produto/salvar', methods=['POST'])
def salvar_produto():
    try:
        nome = request.form.get("nome")
        categoria = request.form.get("categoria")
        tipo_produto = request.form.get("tipo_produto")
        estoque_minimo = request.form.get("estoque_minimo", 0)
        validade = request.form.get("validade")
        lote = request.form.get("lote")
        localizacao = request.form.get("localizacao")
        rfid = request.form.get("RFID")
        descricao = request.form.get("descricao", "Sem descrição")
        fornecedor = request.form.get("fornecedor", "Não informado")
        arquivo_foto = request.files.get('foto')
        caminho_foto_banco = None

        if arquivo_foto and arquivo_foto.filename != '':
            if not os.path.exists(PASTA_FOTOS):
                os.makedirs(PASTA_FOTOS)
                
            # Limpa o nome do arquivo para evitar bugs no sistema
            nome_arquivo_seguro = secure_filename(arquivo_foto.filename)
            
            # Monta o caminho onde o arquivo vai ser salvo 
            caminho_final_disco = os.path.join(PASTA_FOTOS, nome_arquivo_seguro)
            
            # Salva a imagem na pasta
            arquivo_foto.save(caminho_final_disco)
            
            # texto para salvar na coluna do banco de dados
            caminho_foto_banco = caminho_final_disco

        novo_produto = Produto(
            nome=nome,
            categoria=categoria,
            tipo_produto=tipo_produto,
            estoque_minimo=estoque_minimo,
            validade=validade,
            lote=lote,
            localizacao=localizacao,
            RFID=rfid,
            descricao=descricao,
            fornecedor=fornecedor,
            foto=caminho_foto_banco
        )

        erros = novo_produto.validate()
        if erros:
            for erro in erros:
                flash(erro, "erro")
            return redirect(url_for('listar_produtos'))

        novo_produto.insert()
        
        flash("Produto cadastrado no estoque com sucesso!", "sucesso")
    except Exception as e:
        flash(f"Erro ao cadastrar: {e}", "erro")
        print(f"Erro técnico: {e}")

    return redirect(url_for('listar_produtos'))


@app.route("/produto/excluir/<int:produto_id>", methods=["GET", "POST"]) # Adicionado GET para o link funcionar
def excluir_produto(produto_id):
    try:
        # garda o produto encontrado dentro da variável 'produto'
        produto = Produto.find_by_id(produto_id) 
        
        if produto:
            produto.delete()  
            flash("Produto excluído com sucesso.", "sucesso")
        else:
            flash("Produto não encontrado.", "erro")
    except Exception as e:
        flash(f"Erro ao excluir produto: {e}", "erro")
    return redirect(url_for('estoque'))

# --- LOCAL NO ESTOQUE ---
@app.route('/local_armazenamento/criar', methods=['POST'])
def criar_local_armazenamento():
    conexao = None
    cursor = None

    try:
        dados = request.get_json()

        if not dados:
            return jsonify({
                "sucesso": False,
                "mensagem": "Dados não enviados."
            }), 400

        rua_cor = dados.get("rua_cor", "").strip()
        prateleira_numero = dados.get("prateleira_numero")

        if not rua_cor or not prateleira_numero:
            return jsonify({
                "sucesso": False,
                "mensagem": "Preencha a rua/cor e a prateleira."
            }), 400

        if len(rua_cor) > 50:
            return jsonify({
                "sucesso": False,
                "mensagem": "A identificação da rua/cor deve ter até 50 caracteres."
            }), 400

        try:
            prateleira_numero = int(prateleira_numero)

            if prateleira_numero <= 0:
                raise ValueError

        except (ValueError, TypeError):
            return jsonify({
                "sucesso": False,
                "mensagem": "Informe um número de prateleira válido."
            }), 400

        conexao = Database.connect()
        cursor = conexao.cursor(dictionary=True)

        # Verifica se o local já existe
        cursor.execute("""
            SELECT local_id
            FROM local_armazenamento
            WHERE rua_cor = %s
              AND prateleira_numero = %s
        """, (rua_cor, prateleira_numero))

        existente = cursor.fetchone()

        if existente:
            return jsonify({
                "sucesso": False,
                "mensagem": "Esse local já está cadastrado."
            }), 409

        # Cadastra o novo local
        cursor.execute("""
            INSERT INTO local_armazenamento
            (rua_cor, prateleira_numero)
            VALUES (%s, %s)
        """, (rua_cor, prateleira_numero))

        conexao.commit()

        local_id = cursor.lastrowid
        localizacao = f"{rua_cor} - Prateleira {prateleira_numero}"

        return jsonify({
            "sucesso": True,
            "local_id": local_id,
            "localizacao": localizacao,
            "mensagem": "Local cadastrado com sucesso!"
        })

    except Exception as e:
        if conexao:
            conexao.rollback()

        print(f"Erro ao cadastrar local: {e}")

        return jsonify({
            "sucesso": False,
            "mensagem": "Erro ao cadastrar o local."
        }), 500

    finally:
        if cursor:
            cursor.close()
        if conexao:
            conexao.close()


# --- ROTAS DE SENSORES ---
@app.route('/sensores', methods=['GET'])
def listar_sensores():
    try:
        lista_sensores = Sensor.find_all(order_by="timestamp DESC")
        nomes_sensores = [s.sensor_nome for s in lista_sensores]
        
        return render_template('sensor.html', sensores=nomes_sensores)
        
    except Exception as e:
        return f"Erro ao carregar a tela de sensores: {str(e)}", 500    

# --- ROTAS DE ACESSIBILIDADE ---
@app.route('/acessibilidade/alto-contraste')
def alternar_alto_contraste():
    """Ativa ou desativa o modo de alto contraste na sessão."""
    session['alto_contraste'] = not session.get('alto_contraste', False)
    
    # Redireciona o usuário para a página em que ele já estava
    pagina_anterior = request.referrer or url_for('dashboard')
    return redirect(pagina_anterior)

@app.route('/acessibilidade/fonte/<acao>')
def alterar_fonte(acao):
    """Aumenta, diminui ou reseta o tamanho do texto."""
    tamanho_atual = session.get('tamanho_fonte', 100) # valor padrão em %
    
    if acao == 'aumentar' and tamanho_atual < 150:
        session['tamanho_fonte'] = tamanho_atual + 10
    elif acao == 'diminuir' and tamanho_atual > 80:
        session['tamanho_fonte'] = tamanho_atual - 10
    elif acao == 'resetar':
        session['tamanho_fonte'] = 100
        
    pagina_anterior = request.referrer or url_for('dashboard')
    return redirect(pagina_anterior)

# --- TELA DE ERRO 404 ---
# Rota que retorna para a tela de erro 404 se houver erro de carregamento no link
@app.errorhandler(404)
def pagina_nao_encontrada(error):
    return render_template('404.html'), 404

@app.errorhandler(405)
def pagina_nao_encontrada(error):
    return render_template('404.html'), 405

# Captura erro 500 (Erro interno do servidor / Falha de carregamento no código)
@app.errorhandler(500)
def erro_interno_servidor(error):
    return render_template('404.html'), 500


# --- Informações do footer ---
@app.route('/politica-privacidade')
def politica_privacidade():
    return render_template('politica_privacidade.html')

@app.route('/termos-de-uso')
def termos_uso():
    return render_template('termos_uso.html')

@app.route('/lgpd')
def lgpd():
    return render_template('lgpd.html')

@app.route('/solucoes')
def solucoes():
    return render_template('solucoes.html')

@app.route('/integracoes')
def integracoes():
    return render_template('integracoes.html')

@app.route('/automacao')
def automacao():
    return render_template('automacao.html')



# --- TELA DE CONFIGURAÇÂO ---
@app.context_processor
def injetar_globalmente():
    funcionario_id = session.get('funcionario_id', 1)
    
    # 1. Busca foto de perfil ativa do funcionário
    foto_menu = 'sem_foto.jpg'
    conexao = None
    cursor = None
    try:
        conexao = obter_conexao()
        cursor = conexao.cursor(dictionary=True)
        cursor.execute(
            "SELECT caminho_arquivo FROM fotos_perfil WHERE funcionario_id = %s AND atual = TRUE", 
            (funcionario_id,)
        )
        resultado_foto = cursor.fetchone()
        if resultado_foto and resultado_foto.get('caminho_arquivo'):
            foto_menu = resultado_foto['caminho_arquivo']
    except Exception as e:
        print(f"Erro ao buscar foto global do menu: {e}")
    finally:
        if cursor: 
            cursor.close()
        if conexao: 
            conexao.close()

    # 2. Busca configurações e preferências de exibição do usuário
    dados_banco = Configuracao.buscar_por_funcionario(funcionario_id)
    if not dados_banco:
        dados_banco = {
            "tema": "claro",
            "notificacoes": True,
            "idioma": "pt-BR",
            "idioma_curto": "pt"
        }
    else:
        # Garante uniformidade nos valores e tipos de dados
        if dados_banco.get('idioma') == 'en-US':
            dados_banco['idioma_curto'] = 'en'
        else:
            dados_banco['idioma_curto'] = 'pt'
            
        dados_banco['notificacoes'] = bool(dados_banco.get('notificacoes', True))

    # Disponibiliza estas variáveis em TODOS os templates .html automaticamente
    return dict(
        usuario_foto=foto_menu,
        config=dados_banco,
        alto_contraste=session.get('alto_contraste', False),
        tamanho_fonte=session.get('tamanho_fonte', 100)
    )


# ROTAS DA TELA DE CONFIGURAÇÕES
@app.route('/configuracao')  # ou /perfil, dependendo da sua rota
def configuracao():
    funcionario_id = session.get('funcionario_id')
    
    if not funcionario_id:
        return redirect(url_for('login'))
    
    conexao = obter_conexao()
    cursor = conexao.cursor(dictionary=True) 
    
    try:
        # Busca Nome, Email, Cargo e demais campos do usuário logado
        cursor.execute("""
            SELECT nome, e_mail, cargo, telefone, data_nascimento, setor, sobre_mim 
            FROM funcionario 
            WHERE funcionario_id = %s
        """, (funcionario_id,))
        
        # Usamos fetchone() para trazer os dados do usuário direto em um dicionário
        funcionario_dados = cursor.fetchone()

        # Busca a foto do perfil
        cursor.execute("""
            SELECT caminho_arquivo 
            FROM fotos_perfil 
            WHERE funcionario_id = %s AND atual = TRUE
        """, (funcionario_id,))
        resultado_foto = cursor.fetchone()
        
        foto_do_banco = resultado_foto['caminho_arquivo'] if resultado_foto else 'imagens/sem-foto.png'

    except mysql.connector.Error as erro:
        print(f"Erro ao buscar dados do perfil: {erro}")
        funcionario_dados = None
        foto_do_banco = 'imagens/sem-foto.png'
        
    finally:
        cursor.close()
        conexao.close()
    
    # Envia os dados para o HTML
    return render_template('configuracao.html', usuario_foto=foto_do_banco, funcionario=funcionario_dados)


@app.route('/api/salvar_notificacoes', methods=['POST'])
def api_salvar_notificacoes():
    funcionario_id = session.get('funcionario_id', 1)
    dados_recebidos = request.get_json() or {}
    
    # Captura o estado do switch enviada via AJAX
    status_notificacoes = dados_recebidos.get('notificacoes', True)
    
    existente = Configuracao.buscar_por_funcionario(funcionario_id) or {}
    
    config = Configuracao(
        funcionario_id=funcionario_id,
        tema=existente.get('tema', 'claro'),
        notificacoes=status_notificacoes,
        idioma=existente.get('idioma', 'pt-BR'),
        configuracao_id=existente.get('configuracao_id')
    )
    
    erros = config.validate()
    if erros:
        return jsonify({"sucesso": False, "erros": erros}), 400
        
    if config.configuracao_id:
        config.update(config.configuracao_id)
    else:
        config.insert()
        
    return jsonify({"sucesso": True})


@app.route('/api/salvar_idioma', methods=['POST'])
def api_salvar_idioma():
    funcionario_id = session.get('funcionario_id', 1)
    dados_recebidos = request.get_json() or {}
    
    idioma_html = dados_recebidos.get('idioma', 'pt-BR')
    
    # Mapeamento do frontend (Select HTML) para o backend (Padrão ISO)
    if idioma_html == 'en':
        idioma_html = 'en-US'
    elif idioma_html == 'pt':
        idioma_html = 'pt-BR'
        
    existente = Configuracao.buscar_por_funcionario(funcionario_id) or {}
    
    config = Configuracao(
        funcionario_id=funcionario_id,
        tema=existente.get('tema', 'claro'),
        notificacoes=bool(existente.get('notificacoes', True)),
        idioma=idioma_html,
        configuracao_id=existente.get('configuracao_id')
    )
    
    erros = config.validate()
    if erros:
        return jsonify({"sucesso": False, "erros": erros}), 400
        
    if config.configuracao_id:
        config.update(config.configuracao_id)
    else:
        config.insert()
        
    return jsonify({"sucesso": True})


@app.route('/api/salvar_aparencia', methods=['POST'])
def api_salvar_aparencia():
    funcionario_id = session.get('funcionario_id', 1)
    dados_recebidos = request.get_json() or {}
    
    tema_selecionado = dados_recebidos.get('tema', 'claro')
    existente = Configuracao.buscar_por_funcionario(funcionario_id) or {}
    
    config = Configuracao(
        funcionario_id=funcionario_id,
        tema=tema_selecionado,
        notificacoes=bool(existente.get('notificacoes', True)),
        idioma=existente.get('idioma', 'pt-BR'),
        configuracao_id=existente.get('configuracao_id')
    )
    
    erros = config.validate()
    if erros:
        return jsonify({"sucesso": False, "erros": erros}), 400
        
    if config.configuracao_id:
        config.update(config.configuracao_id)
    else:
        config.insert()
        
    return jsonify({"sucesso": True})

# ESQUECI A SENHA
@app.route("/esqueci-senha", methods=["GET", "POST"])
def esqueci_senha():
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        cpf = request.form.get("cpf", "").strip()
        data_nascimento = request.form.get("data_nascimento", "").strip()

        # Limpa o CPF digitado (deixa apenas números)
        cpf_limpo = re.sub(r"\D", "", cpf)

        conexao = None
        cursor = None
        
        try:
            conexao = obter_conexao()
            cursor = conexao.cursor(dictionary=True)

            # A query SQL trata o CPF removendo pontos e traços do banco
            # para garantir a comparação correta independente do formato salvo
            sql = """
                SELECT funcionario_id
                FROM funcionario
                WHERE LOWER(e_mail) = LOWER(%s)
                  AND REPLACE(REPLACE(CPF, '.', ''), '-', '') = %s
                  AND data_nascimento = %s
                LIMIT 1
            """
            cursor.execute(sql, (email, cpf_limpo, data_nascimento))
            funcionario = cursor.fetchone()

        except mysql.connector.Error as erro:
            print(f"Erro ao verificar dados para recuperação: {erro}")
            flash("Ocorreu um erro ao verificar seus dados.", "erro")
            return redirect(url_for("esqueci_senha"))

        finally:
            if cursor:
                cursor.close()
            if conexao:
                conexao.close()

        if funcionario:
            return render_template(
                "redefinir_senha.html",
                funcionario_id=funcionario["funcionario_id"]
            )
        else:
            flash("Os dados informados não correspondem a nenhum funcionário.", "erro")
            return redirect(url_for("esqueci_senha"))

    return render_template("esqueci_senha.html")


# REDEFINIR SENHA
@app.route("/redefinir-senha", methods=["GET", "POST"])
def redefinir_senha():
    # Se o usuário tentar acessar a URL diretamente via GET, redireciona para o início do fluxo
    if request.method == "GET":
        return redirect(url_for("esqueci_senha"))

    funcionario_id = request.form.get("funcionario_id")
    nova_senha = request.form.get("nova_senha", "").strip()
    confirmar_senha = request.form.get("confirmar_senha", "").strip()

    # 1. Verifica se existe o ID do funcionário
    if not funcionario_id:
        flash("Sessão expirada ou funcionário não identificado. Tente novamente.", "erro")
        return redirect(url_for("esqueci_senha"))

    # 2. Verifica se os campos foram preenchidos
    if not nova_senha or not confirmar_senha:
        flash("Preencha os dois campos de senha.", "erro")
        return render_template("redefinir_senha.html", funcionario_id=funcionario_id)

    # 3. Verifica se as senhas são iguais
    if nova_senha != confirmar_senha:
        flash("As senhas não são iguais.", "erro")
        return render_template("redefinir_senha.html", funcionario_id=funcionario_id)

    conexao = None
    cursor = None

    try:
        conexao = obter_conexao()
        cursor = conexao.cursor()

        sql = "UPDATE funcionario SET senha = %s WHERE funcionario_id = %s"
        cursor.execute(sql, (nova_senha, funcionario_id))
        conexao.commit()

        flash("Senha alterada com sucesso! Faça login com sua nova senha.", "sucesso")
        return redirect(url_for("login"))

    except mysql.connector.Error as erro:
        if conexao:
            conexao.rollback()
        print(f"Erro ao redefinir senha: {erro}")
        flash("Erro ao alterar a senha. Tente novamente.", "erro")
        return redirect(url_for("esqueci_senha"))

    finally:
        if cursor:
            cursor.close()
        if conexao:
            conexao.close()


# NOTIFICAÇÕES
# LISTAR NOTIFICAÇÕES
@app.route("/api/notificacoes", methods=["GET"])
def listar_notificacoes():
    funcionario_id = session.get("funcionario_id")

    if not funcionario_id:
        return jsonify({"erro": "Não autenticado"}), 401

    try:
        notificacoes = Notificacao.listar(funcionario_id)

        resultado = []

        for notificacao in notificacoes:
            resultado.append({
                "id": notificacao["id"],
                "tipo": notificacao["tipo"],
                "titulo": notificacao["titulo"],
                "mensagem": notificacao["mensagem"],
                "link": notificacao["link"],
                "lida": bool(notificacao["lida"]),
                "data": (
                    notificacao["data_hora"].strftime("%d/%m/%Y %H:%M")
                    if notificacao["data_hora"]
                    else ""
                )
            })

        return jsonify(resultado)

    except Exception as e:
        print(f"Erro ao listar notificações: {e}")
        return jsonify({"erro": "Erro ao carregar notificações"}), 500


# CONTADOR DE TODAS AS NOTIFICAÇÕES
@app.route("/api/notificacoes/contador", methods=["GET"])
def contador_notificacoes():
    funcionario_id = session.get("funcionario_id")

    if not funcionario_id:
        return jsonify({"erro": "Não autenticado"}), 401

    try:
        total = Notificacao.contar_total(funcionario_id)
        return jsonify({"total": total})

    except Exception as e:
        print(f"Erro ao contar notificações: {e}")
        return jsonify({"erro": "Erro ao contar notificações"}), 500


# MARCAR UMA NOTIFICAÇÃO COMO LIDA
@app.route("/api/notificacoes/<int:id>/ler", methods=["POST"])
def marcar_como_lida(id):
    funcionario_id = session.get("funcionario_id")

    if not funcionario_id:
        return jsonify({"erro": "Não autenticado"}), 401

    try:
        sucesso = Notificacao.marcar_como_lida(id, funcionario_id)

        if sucesso:
            return jsonify({"sucesso": True})

        return jsonify({"erro": "Notificação não encontrada"}), 404

    except Exception as e:
        print(f"Erro ao marcar notificação: {e}")
        return jsonify({"erro": "Erro ao atualizar notificação"}), 500


# MARCAR TODAS COMO LIDAS
@app.route("/api/notificacoes/ler-todas", methods=["POST"])
def marcar_todas_como_lidas():
    funcionario_id = session.get("funcionario_id")

    if not funcionario_id:
        return jsonify({"erro": "Não autenticado"}), 401

    try:
        Notificacao.marcar_todas_como_lidas(funcionario_id)
        return jsonify({"sucesso": True})

    except Exception as e:
        print(f"Erro ao marcar todas como lidas: {e}")
        return jsonify({"erro": "Erro ao atualizar notificações"}), 500


# --- ROTAS DE SUPORTE E CHATBOT ---
@app.route('/suporte')
def suporte():
    return render_template('suporte.html')

@app.route('/chatbot/perguntar', methods=['POST'])
def chatbot_perguntar():
    dados = request.get_json(silent=True) or {}
    mensagem = dados.get('mensagem', '').strip()

    if not mensagem:
        return jsonify({
            "erro": "Digite uma mensagem para continuar."
        }), 400

    try:
        resposta = gerar_resposta(mensagem)

        return jsonify({
            "resposta": resposta
        }), 200

    except Exception as erro:
        print(f"Erro no chatbot: {erro}")

        return jsonify({
            "erro": "Não foi possível gerar uma resposta."
        }), 500

# --- rota de relatorio ---
@app.route('/relatorios-suporte')
def relatorios_suporte():
# Verifica se o funcionário está logado
    if 'funcionario_id' not in session:
        flash('Faça login para acessar esta página.', 'warning')
        return redirect(url_for('login'))
    return render_template('relatorios_suporte.html')


# --- IOT ---

def escutar_esp32_cabo():

    PORTA_COM = 'COM3'
    BAUD_RATE = 115200

    ultima_tag_rfid = None

    time.sleep(3)

    try:
        esp32 = serial.Serial(
            PORTA_COM,
            BAUD_RATE,
            timeout=1
        )

        print(f"[SUCESSO USB] ESP32 conectada em {PORTA_COM}")

    except Exception as e:
        print(f"[ERRO USB]: {e}")
        return
    
    while True:

        try:

            if esp32.in_waiting > 0:

                linha = esp32.readline().decode(
                    'utf-8',
                    errors='ignore'
                ).strip()

                if not linha:
                    continue

                print("[ESP32]", linha)

                # =================================
                # RECEBER TEMPERATURA
                # =================================

                if linha.startswith("DHT:"):

                    try:
                        dados = linha.replace("DHT:", "").split(";")

                        temperatura = float(dados[0])
                        umidade = float(dados[1])
                        led_verde = int(dados[2])
                        led_vermelho = int(dados[3])

                        conexao = obter_conexao()
                        cursor = conexao.cursor()

                        sql = """
                            INSERT INTO leituras
                            (device_id, sensor, temperatura, umidade,
                            rfid_uid, timestamp)
                            VALUES (%s, %s, %s, %s, %s, NOW())
                        """

                        cursor.execute(sql, (
                            'FLOWTECH_ESP32',
                            'DHT11',
                            temperatura,
                            umidade,
                            ultima_tag_rfid
                        ))

                        conexao.commit()

                        print(f"[BANCO] Temperatura: {temperatura} °C")
                        print(f"[BANCO] Umidade: {umidade}%")
                        print(f"[LED] Verde: {led_verde} | Vermelho: {led_vermelho}")

                    except Exception as erro:
                        print("[ERRO AO SALVAR DHT11]:", erro)

                    finally:
                        if cursor:
                            cursor.close()
                        if conexao:
                            conexao.close()

                # =================================
                # RECEBER RFID
                # =================================

                elif linha.startswith("RFID:"):

                    tag_lida = linha.replace("RFID:", "").strip()

                    ultima_tag_rfid = tag_lida

                    print("[USB] RFID recebido:", tag_lida)

                    conexao = obter_conexao()
                    cursor = conexao.cursor(dictionary=True)

                    try:

                        query = """
                            SELECT id, device_id, sensor, temperatura, umidade, rfid_uid,
                                DATE_FORMAT(timestamp, '%H:%i:%s') as horario
                            FROM leituras
                            WHERE sensor = 'DHT11'
                            ORDER BY timestamp DESC
                            LIMIT %s
                        """

                        cursor.execute(query, (tag_lida,))
                        produto = cursor.fetchone()

                        if produto:

                            print(
                                f"[BANCO] {produto['nome']} | "
                                f"{produto['localizacao']}"
                            )

                            resposta = (
                                f"{produto['nome']};"
                                f"{produto['localizacao']}\n"
                            )

                        else:

                            print("[BANCO] Produto não encontrado.")

                            resposta = "404\n"

                    except mysql.connector.Error as erro:

                        print("[ERRO SQL RFID]:", erro)
                        resposta = "500\n"

                    finally:

                        cursor.close()
                        conexao.close()

                    esp32.write(resposta.encode('utf-8'))

            time.sleep(0.05)

        except Exception as e:

            print("[ERRO DE CONEXÃO USB]:", e)

            try:
                esp32.close()
            except:
                pass

            break
        

# ------ IOT ------

ULTIMA_TAG_LIDA = None
PROJETO = "flowtech"

ESTADO_IOT = {
    "geladeira": {
        "online": False,
        "temperatura": "--",
        "umidade": "--",
        "status": "Aguardando Wi-Fi..."
    },
    "empilhadeira": {
        "online": False,
        "ultima_tag": "--",
        "produto": "Nenhum item lido",
        "localizacao": "--"
    }
}

# =====================================================
# MONITORAMENTO DAS REQUISICOES IOT
# =====================================================

@app.before_request
def monitorar_iot():
    if request.path.startswith("/api/iot") and request.method == "POST":
        print("\n========================================", flush=True)
        print("[IOT] REQUISICAO RECEBIDA PELO FLASK", flush=True)
        print("Rota:", request.path, flush=True)
        print("Metodo:", request.method, flush=True)
        print("Dados:", request.get_json(silent=True), flush=True)
        print("========================================", flush=True)

# =====================================================
# 0. ROTAS DE ESTADO E HISTORICO PARA O DASHBOARD
# =====================================================

@app.route("/api/iot", methods=["GET"])
def obter_estado_iot():
    return jsonify(ESTADO_IOT), 200

@app.route("/api/iot/empilhadeira/online", methods=["POST"])
def empilhadeira_online():
    ESTADO_IOT["empilhadeira"]["online"] = True

    print("[WIFI] Empilhadeira conectada na tomada!", flush=True)

    return jsonify({"status": "Empilhadeira online"}), 200

@app.route("/api/iot/historico", methods=["GET"])
def obter_historico_geladeira():
    db = None
    cursor = None

    try:
        db = obter_conexao()
        cursor = db.cursor(dictionary=True)

        cursor.execute("""
            SELECT temperatura, umidade
            FROM leituras
            WHERE sensor = 'DHT11' AND temperatura IS NOT NULL
            ORDER BY id DESC
            LIMIT 15
        """)

        registros = cursor.fetchall()
        registros.reverse()

        historico = []

        for idx, r in enumerate(registros, start=1):
            historico.append({
                "hora": f"Leitura {idx}",
                "temperatura": float(r["temperatura"]),
                "umidade": float(r["umidade"])
                if r.get("umidade") is not None else 0
            })

        return jsonify(historico), 200

    except Exception as e:
        print("[ERRO HISTORICO]:", e, flush=True)
        return jsonify([]), 200

    finally:
        if cursor:
            cursor.close()

        if db:
            db.close()

# =====================================================
# 1. EMPILHADEIRA - RECEBE RFID E DEVOLVE PRODUTO
# =====================================================

@app.route("/api/iot/rfid", methods=["POST"])
def receber_rfid_wifi():
    global ULTIMA_TAG_LIDA

    dados = request.get_json(silent=True) or {}

    projeto = str(
        dados.get("projeto", PROJETO)
    ).strip().lower()

    if projeto != PROJETO:
        print("[IOT] Projeto RFID ignorado:", projeto, flush=True)
        return jsonify({"erro": "Projeto invalido"}), 400

    tag_lida = str(dados.get("uid", "")).strip()

    tag_limpa = (
        tag_lida.upper()
        .replace("0X", "")
        .replace(":", "")
        .replace("-", "")
        .replace(" ", "")
    )

    if not tag_limpa:
        print("[ERRO RFID] UID vazio.", flush=True)
        return jsonify({"erro": "UID vazio"}), 400

    ULTIMA_TAG_LIDA = tag_limpa

    ESTADO_IOT["empilhadeira"]["online"] = True
    ESTADO_IOT["empilhadeira"]["ultima_tag"] = tag_limpa

    print("\n========================================", flush=True)
    print("[WIFI] RFID RECEBIDO", flush=True)
    print("Projeto:", projeto, flush=True)
    print("UID:", tag_limpa, flush=True)
    print("========================================", flush=True)

    db = None
    cursor = None

    try:
        db = obter_conexao()
        cursor = db.cursor(dictionary=True)

        # Busca aceitando 8 caracteres (73F1DAA6)
        # ou 10 caracteres (73F1DAA6FE)

        query = """
            SELECT nome, localizacao
            FROM produto
            WHERE
                REPLACE(
                    REPLACE(
                        REPLACE(
                            REPLACE(
                                UPPER(TRIM(RFID)),
                                '0X', ''
                            ),
                            ':', ''
                        ),
                        '-', ''
                    ),
                    ' ', ''
                ) LIKE CONCAT(%s, '%%')
            LIMIT 1
        """

        cursor.execute(query, (tag_limpa,))
        produto = cursor.fetchone()

        query_rfid = """
            INSERT INTO leituras
            (device_id, sensor, rfid_uid)
            VALUES (%s, %s, %s)
        """

        cursor.execute(
            query_rfid,
            ("flowtech-empilhadeira", "RFID", tag_limpa)
        )

        db.commit()

        print("[MYSQL] UID RFID gravado com sucesso!", flush=True)

        if produto:
            nome = str(
                produto["nome"] or "Produto sem nome"
            ).replace(";", ",").replace("\n", " ")

            localizacao = str(
                produto["localizacao"] or "Nao informada"
            ).replace(";", ",").replace("\n", " ")

            ESTADO_IOT["empilhadeira"]["produto"] = nome
            ESTADO_IOT["empilhadeira"]["localizacao"] = localizacao

            print("[BANCO] Produto:", nome, flush=True)
            print("[BANCO] Localizacao:", localizacao, flush=True)
            print("[RFID] Produto encontrado com sucesso!", flush=True)

            return jsonify({
                "encontrado": True,
                "projeto": projeto,
                "uid": tag_limpa,
                "nome": nome,
                "localizacao": localizacao
            }), 200

        ESTADO_IOT["empilhadeira"]["produto"] = "Tag nao cadastrada"
        ESTADO_IOT["empilhadeira"]["localizacao"] = "Desconhecida"

        print("[BANCO] RFID nao cadastrado:", tag_limpa, flush=True)

        return jsonify({
            "encontrado": False,
            "projeto": projeto,
            "uid": tag_limpa,
            "mensagem": "Produto nao cadastrado"
        }), 404

    except mysql.connector.Error as erro_sql:
        if db:
            db.rollback()

        print("[ERRO SQL RFID WIFI]:", erro_sql, flush=True)

        return jsonify({
            "erro": "Erro no banco de dados",
            "detalhes": str(erro_sql)
        }), 500

    except Exception as erro:
        if db:
            db.rollback()

        print("[ERRO RFID WIFI]:", erro, flush=True)

        return jsonify({
            "erro": "Erro ao processar RFID",
            "detalhes": str(erro)
        }), 500

    finally:
        if cursor:
            cursor.close()

        if db:
            db.close()

# =====================================================
# 2. GELADEIRA - RECEBE TEMPERATURA E UMIDADE
# =====================================================

@app.route("/api/iot/geladeira", methods=["POST"])
def receber_geladeira_wifi():
    dados = request.get_json(silent=True) or {}

    projeto = str(
        dados.get("projeto", "")
    ).strip().lower()

    if projeto != PROJETO:
        print("[IOT] Projeto ignorado:", projeto, flush=True)
        return jsonify({"erro": "Projeto invalido"}), 400

    db = None
    cursor = None

    try:
        device_id = dados.get("device_id", "flowtech-geladeira")
        temperatura = float(dados["temperatura"])
        umidade = float(dados["umidade"])
        status_geladeira = dados.get("status", "NORMAL")

        if not -40 <= temperatura <= 80:
            raise ValueError("Temperatura fora do intervalo esperado.")

        if not 0 <= umidade <= 100:
            raise ValueError("Umidade fora do intervalo esperado.")

        ESTADO_IOT["geladeira"]["online"] = True
        ESTADO_IOT["geladeira"]["temperatura"] = temperatura
        ESTADO_IOT["geladeira"]["umidade"] = umidade
        ESTADO_IOT["geladeira"]["status"] = status_geladeira

        print("\n================================", flush=True)
        print("[WIFI] LEITURA DA GELADEIRA", flush=True)
        print("================================", flush=True)

        print("Projeto:", projeto, flush=True)
        print("Dispositivo:", device_id, flush=True)
        print("Temperatura:", temperatura, "C", flush=True)
        print("Umidade:", umidade, "%", flush=True)
        print("Status:", status_geladeira, flush=True)

        db = obter_conexao()
        cursor = db.cursor()

        query = """
            INSERT INTO leituras
            (device_id, sensor, temperatura, umidade)
            VALUES (%s, %s, %s, %s)
        """

        cursor.execute(
            query,
            (device_id, "DHT11", temperatura, umidade)
        )

        db.commit()

        print(
            "[MYSQL] Leitura da geladeira gravada com sucesso!",
            flush=True
        )

        return jsonify({
            "sucesso": True,
            "projeto": projeto,
            "temperatura": temperatura,
            "umidade": umidade,
            "status": status_geladeira
        }), 200

    except mysql.connector.Error as erro_sql:
        if db:
            db.rollback()

        print("[ERRO SQL GELADEIRA WIFI]:", erro_sql, flush=True)

        return jsonify({
            "erro": "Erro no banco de dados",
            "detalhes": str(erro_sql)
        }), 500

    except Exception as erro:
        if db:
            db.rollback()

        print("[ERRO GELADEIRA WIFI]:", erro, flush=True)

        return jsonify({
            "erro": "Erro ao processar dados da geladeira",
            "detalhes": str(erro)
        }), 500

    finally:
        if cursor:
            cursor.close()

        if db:
            db.close()

if __name__ == "__main__":

    thread_usb = threading.Thread(
        target=escutar_esp32_cabo,
        daemon=True
    )

    thread_usb.start()

    app.run(
        host='0.0.0.0',
        port=3000,
        debug=True,
        use_reloader=False
    )