"""Tests for command-block formatting, heredoc validation, and prompt rules."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from app import has_unclosed_heredoc, strip_outer_markdown_fence
from prompts import SYSTEM_INSTRUCTION

FORK_RESPONSE = """if [ -e process.c ] || [ -e process ]; then
    echo "Error: target file already exists." >&2
else
cat > process.c <<'EOF'
#include <stdio.h>
#include <unistd.h>
#include <sys/wait.h>

int main(void)
{
    pid_t pid = fork();

    if (pid < 0)
        return 1;

    if (pid == 0)
        printf("Child: %d\\n", getpid());
    else {
        wait(NULL);
        printf("Parent: %d\\n", getpid());
    }

    return 0;
}
EOF

gcc process.c -o process && ./process
fi"""

SHELL_EVEN_ODD_RESPONSE = """if [ -e evenodd ]; then
    echo "Error: evenodd already exists." >&2
else
cat > evenodd <<'EOF'
#!/bin/bash

read -p "Enter a number: " n

if (( n % 2 == 0 ))
then
    echo "Even"
else
    echo "Odd"
fi
EOF

chmod +x evenodd && ./evenodd
fi"""

LINUX_MKDIR_RESPONSE = "mkdir -p DPOS_Regdno/DPOSass1/dir1"

MULTITHREAD_ALTERNATE_RESPONSE = """if [ -e alternate.c ] || [ -e alternate ]; then
    echo "Error: target file already exists." >&2
else
cat > alternate.c <<'EOF'
#include <stdio.h>
#include <pthread.h>
#include <semaphore.h>

sem_t odd, even;

void *printOdd(void *arg)
{
    for (int i = 1; i <= 20; i += 2) {
        sem_wait(&odd);
        printf("%d ", i);
        sem_post(&even);
    }
    return NULL;
}

void *printEven(void *arg)
{
    for (int i = 2; i <= 20; i += 2) {
        sem_wait(&even);
        printf("%d ", i);
        sem_post(&odd);
    }
    return NULL;
}

int main(void)
{
    pthread_t t1, t2;

    sem_init(&odd, 0, 1);
    sem_init(&even, 0, 0);

    pthread_create(&t1, NULL, printOdd, NULL);
    pthread_create(&t2, NULL, printEven, NULL);

    pthread_join(t1, NULL);
    pthread_join(t2, NULL);

    sem_destroy(&odd);
    sem_destroy(&even);

    printf("\\n");
    return 0;
}
EOF

gcc alternate.c -o alternate -pthread && ./alternate
fi"""

PRODUCER_CONSUMER_RESPONSE = """if [ -e prodcons.c ] || [ -e prodcons ]; then
    echo "Error: target file already exists." >&2
else
cat > prodcons.c <<'EOF'
#include <stdio.h>
#include <pthread.h>
#include <semaphore.h>

#define BUFFER_SIZE 5
#define ITEMS 10

int buffer[BUFFER_SIZE];
int in = 0, out = 0;
sem_t empty, full;
pthread_mutex_t mutex;

void *producer(void *arg)
{
    for (int i = 1; i <= ITEMS; i++) {
        sem_wait(&empty);
        pthread_mutex_lock(&mutex);
        buffer[in] = i;
        in = (in + 1) % BUFFER_SIZE;
        printf("Produced: %d\\n", i);
        pthread_mutex_unlock(&mutex);
        sem_post(&full);
    }
    return NULL;
}

void *consumer(void *arg)
{
    for (int i = 1; i <= ITEMS; i++) {
        sem_wait(&full);
        pthread_mutex_lock(&mutex);
        int item = buffer[out];
        out = (out + 1) % BUFFER_SIZE;
        printf("Consumed: %d\\n", item);
        pthread_mutex_unlock(&mutex);
        sem_post(&empty);
    }
    return NULL;
}

int main(void)
{
    pthread_t prod, cons;
    sem_init(&empty, 0, BUFFER_SIZE);
    sem_init(&full, 0, 0);
    pthread_mutex_init(&mutex, NULL);

    pthread_create(&prod, NULL, producer, NULL);
    pthread_create(&cons, NULL, consumer, NULL);
    pthread_join(prod, NULL);
    pthread_join(cons, NULL);

    pthread_mutex_destroy(&mutex);
    sem_destroy(&empty);
    sem_destroy(&full);
    return 0;
}
EOF

gcc prodcons.c -o prodcons -pthread && ./prodcons
fi"""

PROCESS_MANAGEMENT_RESPONSE = """if [ -e loop_proc.c ] || [ -e loop_proc ]; then
    echo "Error: target file already exists." >&2
else
cat > loop_proc.c <<'EOF'
#include <stdio.h>
#include <unistd.h>

int main(void)
{
    while (1) {
        sleep(1);
    }
    return 0;
}
EOF

if gcc loop_proc.c -o loop_proc; then
    ./loop_proc &
    pid=$!
    sleep 1
    ps -p "$pid" -o pid,ppid,stat,comm
    kill "$pid" 2>/dev/null
    wait "$pid" 2>/dev/null
fi
fi"""

PYTHON_COMMAND_RESPONSE = """if [ -e hello.py ]; then
    echo "Error: hello.py already exists." >&2
else
cat > hello.py <<'EOF'
print(sum(range(1, 6)))
EOF

python3 hello.py
fi"""


def extract_heredocs(command_block: str) -> dict[str, str]:
    """Extract filename -> content pairs from `cat > filename <<'EOF'` heredocs."""
    pattern = re.compile(
        r"^cat > ([^\s]+) <<'([A-Za-z_][A-Za-z0-9_]*)'\r?\n(.*?)\r?\n\2$",
        re.MULTILINE | re.DOTALL,
    )
    return {match.group(1): match.group(3) for match in pattern.finditer(command_block)}


@pytest.mark.parametrize(
    "block",
    [
        FORK_RESPONSE,
        SHELL_EVEN_ODD_RESPONSE,
        LINUX_MKDIR_RESPONSE,
        MULTITHREAD_ALTERNATE_RESPONSE,
        PRODUCER_CONSUMER_RESPONSE,
        PROCESS_MANAGEMENT_RESPONSE,
        PYTHON_COMMAND_RESPONSE,
    ],
)
def test_command_blocks_have_no_fences_prompts_or_editors(block: str) -> None:
    assert "```" not in block
    assert "nano " not in block
    assert "vim " not in block
    assert "gedit " not in block
    assert "sudo " not in block
    assert not any(line.lstrip().startswith("$ ") for line in block.splitlines())
    assert not has_unclosed_heredoc(block)


@pytest.mark.parametrize(
    "block",
    [
        FORK_RESPONSE,
        SHELL_EVEN_ODD_RESPONSE,
        MULTITHREAD_ALTERNATE_RESPONSE,
        PRODUCER_CONSUMER_RESPONSE,
        PROCESS_MANAGEMENT_RESPONSE,
        PYTHON_COMMAND_RESPONSE,
    ],
)
def test_command_blocks_protect_existing_files_without_top_level_exit(block: str) -> None:
    assert "if [ -e " in block
    assert "already exists" in block
    assert "exit 1" not in block


def test_c_programs_use_quoted_heredoc_and_conditional_compilation() -> None:
    for block in (FORK_RESPONSE, MULTITHREAD_ALTERNATE_RESPONSE, PRODUCER_CONSUMER_RESPONSE):
        files = extract_heredocs(block)
        assert len(files) == 1
        filename, source = next(iter(files.items()))
        assert filename.endswith(".c")
        assert "#include <stdio.h>" in source
        assert "int main(" in source
        assert " && ./" in block


def test_multithreaded_programs_compile_with_pthread() -> None:
    assert "gcc alternate.c -o alternate -pthread && ./alternate" in MULTITHREAD_ALTERNATE_RESPONSE
    assert "gcc prodcons.c -o prodcons -pthread && ./prodcons" in PRODUCER_CONSUMER_RESPONSE


def test_process_management_captures_real_pid_and_cleans_up() -> None:
    assert "pid=$!" in PROCESS_MANAGEMENT_RESPONSE
    assert 'ps -p "$pid"' in PROCESS_MANAGEMENT_RESPONSE
    assert 'kill "$pid"' in PROCESS_MANAGEMENT_RESPONSE
    assert 'wait "$pid"' in PROCESS_MANAGEMENT_RESPONSE


def test_shell_script_sets_executable_permission() -> None:
    files = extract_heredocs(SHELL_EVEN_ODD_RESPONSE)
    assert "evenodd" in files
    assert files["evenodd"].startswith("#!/bin/bash\n")
    assert "chmod +x evenodd" in SHELL_EVEN_ODD_RESPONSE


def test_strip_outer_markdown_fence_preserves_internal_indentation() -> None:
    wrapped = "```bash\nmkdir -p a/b\ncat > test.c <<'EOF'\nint main(void) {\n    return 0;\n}\nEOF\n```"
    cleaned = strip_outer_markdown_fence(wrapped)
    assert not cleaned.startswith("```")
    assert not cleaned.endswith("```")
    assert "    return 0;" in cleaned


def test_has_unclosed_heredoc_detection() -> None:
    incomplete = "cat > broken.c <<'EOF'\n#include <stdio.h>\nint main(void) {"
    assert has_unclosed_heredoc(incomplete) is True

    complete = "cat > ok.c <<'EOF'\n#include <stdio.h>\nEOF\ngcc ok.c -o ok && ./ok"
    assert has_unclosed_heredoc(complete) is False

    cpp_shift = "In C++, std::cout << x << std::endl; outputs x."
    assert has_unclosed_heredoc(cpp_shift) is False


def test_isolated_python_heredoc_execution(tmp_path: Path) -> None:
    files = extract_heredocs(PYTHON_COMMAND_RESPONSE)
    assert "hello.py" in files
    target = tmp_path / "hello.py"
    target.write_text(files["hello.py"], encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(target)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    assert result.stdout.strip() == "15"


def test_system_instruction_contains_core_rules() -> None:
    required_phrases = [
        "cat > filename <<'EOF'",
        "-pthread",
        "vfork()",
        "sudo",
        "Markdown code fences",
        "existing files",
        "undefined behavior",
    ]
    for phrase in required_phrases:
        assert phrase in SYSTEM_INSTRUCTION
