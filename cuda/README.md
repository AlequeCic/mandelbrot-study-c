# Mandelbrot CUDA · benchmark da Etapa 3

O benchmark gera dados brutos, tabelas e gráficos da seção **3. Resultados**. Execute em um host com GPU NVIDIA, driver compatível, CUDA Toolkit com `nvcc`, compilador C/C++ suportado pelo Toolkit, CMake 3.24 ou superior e Python 3.10 ou superior. Use o Nsight Compute CLI (`ncu`) em um host com acesso aos contadores de desempenho para obter as métricas diretas dos warps.

## Compilação

Na raiz do repositório, compile em modo Release. No Windows, execute os comandos em um terminal de desenvolvedor x64 do Visual Studio com Ninja no PATH. Na opção `CMAKE_CUDA_ARCHITECTURES`, indique a arquitetura da GPU alvo. O exemplo usa `86` para compute capability 8.6.

```text
cmake -S cuda/code -B cuda/build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CUDA_ARCHITECTURES=86
cmake --build cuda/build
python -m pip install -r cuda/code/requirements.txt
```

A compilação cria `mandelbrot_cuda` e `serial_reference` no mesmo diretório, com a extensão `.exe` no Windows. A referência usa o mesmo fonte serial da Etapa 2 e pode ser compilada sem MPI. O arquivo `cuda_build.txt` registra compiladores, arquitetura e flags e é incluído nos metadados da execução.

Por padrão, a contração em FMA fica desativada no CUDA e na referência serial. Para investigar divergências numéricas, faça outra compilação com `-DMANDELBROT_CUDA_FMA=ON` em um diretório de build separado e compare a corretude com a compilação padrão. Registre a evidência e use `--tolerance-justification` se uma diferença dentro do limite tiver uma causa confirmada. [Opções do compilador NVIDIA](https://docs.nvidia.com/cuda/cuda-compiler-driver-nvcc/index.html)

## Rodada completa

Escolha um diretório de saída novo. No Windows, use `.exe` nos dois caminhos de executável.

```text
python cuda/code/run_cuda_benchmarks.py --cuda-executable cuda/build/mandelbrot_cuda --serial-executable cuda/build/serial_reference --output-dir cuda/resultados_etapa3 --ncu-executable ncu
```

A rodada padrão usa uma execução de aquecimento e três medições por configuração. Use `--warmup` e `--repetitions` para ajustar. O Nsight Compute também pode ser executado em uma segunda rodada no mesmo host. O perfil usa as configurações Seahorse que ficaram registradas na coleta.

```text
python cuda/code/profile_cuda_warps.py --cuda-executable cuda/build/mandelbrot_cuda --output-dir cuda/resultados_etapa3
python cuda/code/generate_cuda_report.py cuda/resultados_etapa3
```

Para conferir o fluxo com pouca carga, acrescente `--size 65 --strong-workers 1 2 --weak-sizes 65 130 --weak-base-workers 1` e escolha outro diretório de saída. Use a rodada padrão para os dados oficiais da seção 3. O executável CUDA também aceita uma rodada manual e usa `-` no argumento de saída para pular a gravação.

```text
cuda/build/mandelbrot_cuda static standard 4096 16 16 - --warmup 1 --repetitions 3
```

## Medições

| Experimento | O que é coletado |
| --- | --- |
| Corretude | Comparação pixel a pixel dos binários `int32_t` com a referência serial no mesmo host. A aprovação exige igualdade exata ou, com justificativa, até 0,01% de pixels divergentes e erro máximo de uma iteração. |
| Caso padrão | Resolução de 4096×4096 e 1.000 iterações máximas. São testados os blocos 8×8, 16×16, 32×8 e 32×32, observados os limites da GPU. A melhor configuração por estratégia usa a menor mediana do tempo de kernel entre as configurações aprovadas. |
| Tempos | Tempo de kernel com eventos CUDA, D2H pela duração da cópia bloqueante e total como kernel + D2H. A etapa H2D é N/A porque a matriz nasce no dispositivo e o domínio chega por argumentos do kernel. A escrita fica separada e é medida na repetição que gera o binário. |
| Seahorse | Caso com 5.000 iterações máximas e domínio de largura 0,003 centrado em (-0,743643887, 0,131825904). As três estratégias usam o mesmo bloco e orçamento de blocos trabalhadores. A rodada instrumentada calcula `(T_max − T_min) / T_max` a partir da duração em ciclos de cada bloco que recebeu trabalho. Esse intervalo inclui esperas do bloco após seu início. |
| Warps | Nsight Compute coleta threads ativas e threads com predicado verdadeiro por instrução de warp. O perfil usa uma execução separada e guarda o log por estratégia. O tempo oficial vem da rodada sem profiling. [Métricas do Nsight Compute](https://docs.nvidia.com/nsight-compute/ComputeTriage/index.html) |
| Escalabilidade | A forte mantém 4096×4096 e varia o número de blocos trabalhadores lançados. A fraca cresce para 8192² e 16384² com aproximadamente o mesmo número de pixels por bloco trabalhador e respeita a memória disponível. Use `--strong-workers`, `--weak-sizes` e `--weak-base-workers` para registrar uma grade experimental diferente. Os blocos trabalhadores são o recurso controlado de lançamento, e o número físico de SMs permanece fixo. |
| Speedup e eficiência | O speedup CUDA usa o tempo serial coletado no host da GPU dividido pelo tempo de kernel ou pelo total. A eficiência normalizada CUDA usa o speedup total dividido pelo número de SMs. A tabela identifica os dados históricos de OpenMP e MPI e o escopo de cada tempo. |

O diretório de saída contém `RELATORIO.md`, CSVs de dados brutos e resumos, `metadata.json`, `benchmark.log` e `graficos/` com figuras PNG. As linhas de `skipped.csv` mostram as configurações omitidas e a razão. O relatório também registra corretude pendente, erros de execução e dados de profiling indisponíveis quando aplicável.
