
CC=cc
prefix=/home/hermes/.hermes/hermes-agent/.worktrees/t_5887bbec/durable/telegram-bot-api/toolchain
exec_prefix=/home/hermes/.hermes/hermes-agent/.worktrees/t_5887bbec/durable/telegram-bot-api/toolchain
bindir=/home/hermes/.hermes/hermes-agent/.worktrees/t_5887bbec/durable/telegram-bot-api/toolchain/bin
libdir=/home/hermes/.hermes/hermes-agent/.worktrees/t_5887bbec/durable/telegram-bot-api/toolchain/lib
includedir=/home/hermes/.hermes/hermes-agent/.worktrees/t_5887bbec/durable/telegram-bot-api/toolchain/include
sysconfdir=/home/hermes/.hermes/hermes-agent/.worktrees/t_5887bbec/durable/telegram-bot-api/toolchain/etc
CPPFLAGS+= -DSUPER_SECURE
CPPFLAGS+=  -Wno-unknown-pragmas -DGN_NODELEN_T=socklen_t -DGN_SERVLEN_T=socklen_t -DGN_FLAGS_T=int -DHAVE_GNU_GETSERVBYNAME_R -DHAVE_PIPE2 -DHAVE_SOCK_CLOEXEC -DHAVE_CLOCK_GETTIME
LD_SET_SONAME = -Wl,--soname,
LIBDL = -ldl
PTHREAD = -lpthread
