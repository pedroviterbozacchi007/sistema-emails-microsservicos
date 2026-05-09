# 📧 Sistema de Email Corporativo Distribuído

Sistema completo de envio de emails utilizando arquitetura de microsserviços, totalmente containerizado com Docker Compose.

## 🏗️ Arquitetura

```
Usuário → Frontend (Flask :8080)
              ↓
         Backend API (Flask :5000)
              ↓              ↓
         ZooKeeper      RabbitMQ (fila)
         (config)            ↓
                        Consumer(s)
                            ↓
                         MailHog (SMTP :1025)
```

### Serviços

| Serviço    | Imagem / Build       | Porta(s)        | Função                                |
|------------|----------------------|-----------------|---------------------------------------|
| ZooKeeper  | cp-zookeeper:7.6.1   | 2181            | Armazenamento de configurações        |
| RabbitMQ   | rabbitmq:3.13-mgmt   | 5672, 15672     | Broker de mensagens (fila persistente)|
| MailHog    | mailhog/mailhog      | 1025, 8025      | SMTP de teste + visualização          |
| Backend    | ./backend            | 5000            | API REST, publica na fila             |
| Consumer   | ./consumer           | –               | Lê fila, envia email via smtplib      |
| Frontend   | ./frontend           | 8080            | Interface web (Flask + HTML/CSS/JS)   |

---

## 🚀 Parte 1 – Sistema Básico (6 containers)

### Pré-requisitos
- Docker ≥ 24.0
- Docker Compose v2

### Executar

```bash
git clone <url-do-repo>
cd email-system

# Subir todos os serviços
docker compose up --build

# Em segundo plano
docker compose up --build -d
```

### Acessar

| Interface       | URL                          |
|-----------------|------------------------------|
| **Frontend**    | http://localhost:8080        |
| **MailHog UI**  | http://localhost:8025        |
| **RabbitMQ UI** | http://localhost:15672 (guest/guest) |
| **Backend API** | http://localhost:5000        |

### Parar

```bash
docker compose down          # mantém volumes
docker compose down -v       # remove volumes também
```

---

## 🔁 Parte 2 – Múltiplos Consumers

O serviço `consumer` não tem `container_name` fixo, então pode ser escalado diretamente:

```bash
# Subir com 3 instâncias do consumer
docker compose up --build --scale consumer=3

# Ou qualquer número
docker compose up --build --scale consumer=5
```

Cada instância processará mensagens em paralelo com `prefetch_count=1`, garantindo distribuição uniforme da carga.

---

## ⚡ Parte 3 – NGINX Load Balancer (Desafio)

### Arquitetura

```
Internet
   ↓
NGINX :80  → frontend_1, frontend_2, frontend_3
NGINX :81  → backend_1,  backend_2,  backend_3
                  ↓
              RabbitMQ
                  ↓
         consumer_1, consumer_2
                  ↓
              MailHog
```

### Executar

```bash
docker compose -f docker-compose.part3.yml up --build

# Em segundo plano
docker compose -f docker-compose.part3.yml up --build -d
```

### Acessar

| Interface       | URL                   |
|-----------------|-----------------------|
| **Frontend LB** | http://localhost:80   |
| **Backend LB**  | http://localhost:81   |
| **MailHog UI**  | http://localhost:8025 |
| **RabbitMQ UI** | http://localhost:15672|

### Verificar distribuição de carga

```bash
# Ver logs de qual instância atendeu cada request
docker logs nginx-lb -f

# Ver logs de cada frontend
docker logs frontend_1 -f
docker logs frontend_2 -f
docker logs frontend_3 -f
```

### Parar

```bash
docker compose -f docker-compose.part3.yml down
```

---

## 🔧 Configuração via ZooKeeper

O Backend e o Consumer leem configurações automaticamente do ZooKeeper no path `/email-system/config/`. Na inicialização, o Backend cria os nodes com valores padrão caso não existam.

| ZooKeeper Path                        | Valor padrão   |
|---------------------------------------|----------------|
| `/email-system/config/rabbitmq_host`  | `rabbitmq`     |
| `/email-system/config/rabbitmq_port`  | `5672`         |
| `/email-system/config/rabbitmq_user`  | `guest`        |
| `/email-system/config/rabbitmq_password` | `guest`     |
| `/email-system/config/rabbitmq_queue` | `email_queue`  |
| `/email-system/config/smtp_host`      | `mailhog`      |
| `/email-system/config/smtp_port`      | `1025`         |

**Fallback:** Se o ZooKeeper estiver indisponível, ambos os serviços usam os valores padrão automaticamente (sem crash).

---

## 🧪 Testando via curl

```bash
# Verificar saúde do backend
curl http://localhost:5000/health

# Status dos serviços
curl http://localhost:5000/status

# Enviar email
curl -X POST http://localhost:5000/send-email \
  -H "Content-Type: application/json" \
  -d '{
    "to": "destino@exemplo.com",
    "from": "origem@empresa.com",
    "subject": "Teste do Sistema",
    "body": "<b>Olá!</b><p>Este é um email de teste em HTML.</p>"
  }'
```

---

## 📁 Estrutura do Projeto

```
email-system/
├── backend/
│   ├── app.py              # API Flask + ZooKeeper + RabbitMQ publisher
│   ├── requirements.txt
│   └── Dockerfile
├── frontend/
│   ├── app.py              # Flask proxy server
│   ├── requirements.txt
│   ├── Dockerfile
│   └── templates/
│       └── index.html      # Interface web completa
├── consumer/
│   ├── consumer.py         # Worker: RabbitMQ → smtplib → MailHog
│   ├── requirements.txt
│   └── Dockerfile
├── nginx/
│   └── nginx.conf          # Config do load balancer (Parte 3)
├── docker-compose.yml      # Parte 1 e 2
├── docker-compose.part3.yml # Parte 3 (NGINX + scaling)
└── README.md
```

---

## 🛠️ Tecnologias Utilizadas

- **Docker & Docker Compose** – Containerização e orquestração
- **Python 3.11** – Linguagem base
- **Flask** – Framework web (frontend e backend)
- **RabbitMQ** – Message broker com fila persistente (`durable=True`)
- **ZooKeeper** – Coordenação e configuração distribuída
- **MailHog** – Servidor SMTP de testes com interface web
- **smtplib** – Biblioteca nativa Python para envio de emails (obrigatório)
- **pika** – Cliente Python para RabbitMQ
- **kazoo** – Cliente Python para ZooKeeper
- **NGINX** – Load balancer (Parte 3)
- **HTML / CSS / JavaScript** – Interface web responsiva

---

## 📝 Notas Técnicas

- **Persistência da fila:** Mensagens são publicadas com `delivery_mode=Persistent` e a fila é declarada com `durable=True`.
- **Reconexão automática:** Consumer implementa back-off exponencial para reconexão ao RabbitMQ.
- **Emails HTML:** O Consumer constrói emails `multipart/alternative` com versão plain text e HTML.
- **Cache de configuração:** O Backend cacheia configs do ZooKeeper por 60 segundos para reduzir overhead.
- **NGINX algoritmo:** `least_conn` — roteia requisições para o servidor com menos conexões ativas.
