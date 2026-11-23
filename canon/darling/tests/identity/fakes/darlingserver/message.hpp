/* Host-test stand-in for darlingserver/message.hpp (0BSD): only what Call::callFromMessage's process and thread lookup
 * uses. The credentials pid is what SO_PASSCRED gives the server; the test sets it to the real pid of the process it
 * plays. An address is an abstract socket name, as a client's autobound one: "\0" and five hex digits of `socket`. */
#ifndef IDENTITY_FAKE_MESSAGE_HPP
#define IDENTITY_FAKE_MESSAGE_HPP
#include <sys/types.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <vector>

namespace DarlingServer {
	struct Address {
		int socket = -1;
		struct sockaddr_un _raw = {};
		size_t _size = sizeof(sa_family_t);

		Address() { _raw.sun_family = AF_UNIX; }
		explicit Address(int id): socket(id) {
			_raw.sun_family = AF_UNIX;
			snprintf(_raw.sun_path + 1, sizeof(_raw.sun_path) - 1, "%05x", id & 0xfffff);
			_size = offsetof(struct sockaddr_un, sun_path) + 6;
		}
		const struct sockaddr_un& raw() const { return _raw; }
		size_t rawSize() const { return _size; }
	};

	class Message {
	public:
		pid_t _pid = -1;
		Address _address;
		std::vector<uint8_t> _data;
		std::vector<int> _fds;

		pid_t pid() const { return _pid; }
		Address address() const { return _address; }
		std::vector<uint8_t>& data() { return _data; }
		int extractDescriptorAtIndex(size_t i) {
			if (i >= _fds.size()) {
				return -1;
			}
			int fd = _fds[i];
			_fds[i] = -1;
			return fd;
		}
	};
};
#endif
