// Run in a Darling guest against the candidate native core.
#include <assert.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <unistd.h>

struct message_x {
    struct msghdr header;
    size_t length;
};

int main(void)
{
    int pair[2];
    assert(socketpair(AF_UNIX, SOCK_DGRAM, 0, pair) == 0);

    struct iovec outgoing[] = { { "a", 1 }, { "bc", 2 } };
    struct message_x messages[2] = {
        { .header.msg_iov = &outgoing[0], .header.msg_iovlen = 1 },
        { .header.msg_iov = &outgoing[1], .header.msg_iovlen = 1 },
    };
    assert(syscall(481, pair[0], messages, 2, 0) == 2);

    char bytes[3] = {0};
    struct iovec incoming[] = { { bytes, 1 }, { bytes + 1, 2 } };
    struct message_x received[3] = {
        { .header.msg_iov = &incoming[0], .header.msg_iovlen = 1 },
        { .header.msg_iov = &incoming[1], .header.msg_iovlen = 1 },
        { .header.msg_iov = &incoming[0], .header.msg_iovlen = 1 },
    };
    assert(syscall(480, pair[1], received, 3, MSG_DONTWAIT) == 2);
    assert(received[0].length == 1 && received[1].length == 2);
    assert(bytes[0] == 'a' && bytes[1] == 'b' && bytes[2] == 'c');
    close(pair[0]);
    close(pair[1]);
    return 0;
}
