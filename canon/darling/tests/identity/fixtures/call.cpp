/**
 * This file is part of Darling.
 *
 * Copyright (C) 2021 Darling developers
 *
 * Darling is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * Darling is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with Darling.  If not, see <http://www.gnu.org/licenses/>.
 */

#define _GNU_SOURCE 1
#include <darlingserver/call.hpp>
#include <darlingserver/server.hpp>
#include <sys/uio.h>
#include <fstream>
#include <cstring>
#include <stdio.h>

#include <darlingserver/logging.hpp>
#include <darlingserver/duct-tape.h>
#include <darlingserver/config.hpp>
#include <sys/fcntl.h>
#include <sys/syscall.h>
#include <darlingserver/kqchan.hpp>

/* lab 3 0220: which of two replies belongs to an interrupted call. A reply's header carries its call number; on a collision
 * the reply matching the frame's interrupted call is kept and the other dropped (logged), instead of throwing (an uncaught
 * throw terminated darlingserver, and every RPC of every process then failed with -111). */
static bool lab3ReplyMatchesCall(DarlingServer::Message& reply, const std::shared_ptr<DarlingServer::Call>& call) {
	if (!call || reply.data().size() < sizeof(dserver_rpc_replyhdr_t)) {
		return false;
	}
	auto header = reinterpret_cast<const dserver_rpc_replyhdr_t*>(reply.data().data());
	return static_cast<unsigned int>(header->number) == static_cast<unsigned int>(call->number());
}

static unsigned int lab3ReplyNumber(DarlingServer::Message& reply) {
	return reply.data().size() < sizeof(dserver_rpc_replyhdr_t) ? 0u : static_cast<unsigned int>(reinterpret_cast<const dserver_rpc_replyhdr_t*>(reply.data().data())->number);
}

static DarlingServer::Log callLog("calls");

DarlingServer::Log DarlingServer::Call::rpcReplyLog("replies");

extern "C" void dserver_frostline_count_call(int pid, unsigned int number);   // lab 2 C24 (server.cpp)

std::shared_ptr<DarlingServer::Call> DarlingServer::Call::callFromMessage(Message&& requestMessage) {
	if (requestMessage.data().size() < sizeof(dserver_rpc_callhdr_t)) {
		throw std::invalid_argument("Message buffer was too small for call header");
	}

	dserver_rpc_callhdr_t* header = reinterpret_cast<dserver_rpc_callhdr_t*>(requestMessage.data().data());
	std::shared_ptr<Call> result = nullptr;
	std::shared_ptr<Process> process = nullptr;
	std::shared_ptr<Thread> thread = nullptr;

	// first, make sure we know this call number
	switch (header->number) {
		case dserver_callnum_s2c:
		case dserver_callnum_push_reply:
		DSERVER_VALID_CALLNUM_CASES
			break;

		default:
			throw std::invalid_argument("Invalid call number");
	}

	dserver_frostline_count_call(requestMessage.pid(), header->number);   // lab 2 C24 (diagnostic counters, off by default)

	// lab 3 v82 (D187, review 4.35 F1): the checkin body (stack hint, lifetime pipe index) is read below, before CALL_CASE's size
	// check; a short checkin message was an out-of-bounds heap read in the server
	if (header->number == dserver_callnum_checkin && requestMessage.data().size() < sizeof(dserver_rpc_call_checkin_t)) {
		throw std::invalid_argument("Message buffer was too small for dserver_call_checkin_t");
	}

	if ((header->number & DSERVER_CALL_UNMANAGED_FLAG) == 0) {
		// now let's lookup (and possibly create) the process and thread making this call
		process = processRegistry().registerIfAbsent(header->pid, [&]() {
			std::shared_ptr<Process> tmp = nullptr;

			int lifetimePipe = -1;

			if (header->number == dserver_callnum_checkin) {
				auto checkinCall = reinterpret_cast<dserver_rpc_call_checkin_t*>(header);
				if (checkinCall->body.lifetime_listener_pipe != -1) {
					lifetimePipe = requestMessage.extractDescriptorAtIndex(checkinCall->body.lifetime_listener_pipe);
					checkinCall->body.lifetime_listener_pipe = -1;
				}
			}

			try {
				tmp = std::make_shared<Process>(requestMessage.pid(), header->pid, static_cast<Process::Architecture>(header->architecture), lifetimePipe);
			} catch (std::system_error e) {
				return tmp;
			}

			Server::sharedInstance().monitorProcess(tmp);
			return tmp;
		});

		if (!process) {
			callLog.error() << "Received call from non-existent process?" << callLog.endLog;

			// ignore this call
			// TODO: instead of ignoring it, we should return a generic reply indicating `-ESRCH` or something like that.
			return nullptr;
		}

		thread = threadRegistry().registerIfAbsent(header->tid, [&]() {
			std::shared_ptr<Thread> tmp = nullptr;

			void* stackHint = nullptr;

			if (header->number == dserver_callnum_checkin) {
				auto checkinCall = reinterpret_cast<dserver_rpc_call_checkin_t*>(header);
				stackHint = reinterpret_cast<void*>(checkinCall->body.stack_hint);
			}

			try {
				tmp = std::make_shared<Thread>(process, header->tid, stackHint);
			} catch (std::system_error e) {
				return tmp;
			}

			tmp->setAddress(requestMessage.address());
			tmp->registerWithProcess();
			return tmp;
		});

		if (!thread) {
			callLog.error() << "Received call from non-existent thread?" << callLog.endLog;

			// ignore this call
			// TODO: instead of ignoring it, we should return a generic reply indicating `-ESRCH` or something like that.
			return nullptr;
		}

		thread->setAddress(requestMessage.address());

		if (process->id() != requestMessage.pid()) {
			throw std::runtime_error("System-reported message PID != darlingserver-recorded PID");
		}
	}

	auto pidString = (process) ? (std::to_string(process->id()) + " (" + std::to_string(process->nsid()) + ")") : (std::to_string(header->pid) + " (-1)");
	auto tidString = (thread) ? (std::to_string(thread->id()) + " (" + std::to_string(thread->nsid()) + ")") : (std::to_string(header->tid) + " (-1)");
	callLog.debug() << "Received call #" << header->number << " (" << dserver_callnum_to_string(header->number) << ") from PID " << pidString << ", TID " << tidString << callLog.endLog;

	if (header->number == dserver_callnum_s2c) {
		// this is an S2C reply

		{
			std::unique_lock lock(thread->_rwlock);

			if (thread->_s2cAbandonedReplies > 0) {
				// lab 3 0226: replies on one thread's socket arrive in call order, so this one answers the oldest abandoned call
				thread->_s2cAbandonedReplies--;
				dprintf(2, "darlingserver: s2c-abandoned-reply-discarded tid=%d (lab 3 0226)\n", (int)thread->id());
				return nullptr;
			}
			if (thread->_s2cReply) {
				// lab 3 0226: never fatal for the whole server; keep the newer reply (the semaphore already counts one)
				dprintf(2, "darlingserver: s2c-duplicate-reply-dropped tid=%d (lab 3 0226)\n", (int)thread->id());
				thread->_s2cReply = std::move(requestMessage);
				return nullptr;
			}

			thread->_s2cReply = std::move(requestMessage);
		}

		dtape_semaphore_up(thread->_s2cReplySempahore);

		return nullptr;
	} else if (header->number == dserver_callnum_push_reply) {
		// this is a reply push
		// (used to send interrupted replies back to the server)

		// Darling D183 (lab 3 v81, review 4.35 F1): the call body is read only when the message holds one, and the client-chosen
		// reply size is bounded before anything is allocated for it (a huge size threw bad_alloc and terminated the server)
		if (requestMessage.data().size() < sizeof(dserver_rpc_call_push_reply_t)) {
			throw std::runtime_error("push_reply message too small");
		}
		auto pushReplyCall = reinterpret_cast<const dserver_rpc_call_push_reply_t*>(requestMessage.data().data());
		if (pushReplyCall->reply_size == 0 || pushReplyCall->reply_size > (1ull << 20)) {
			throw std::runtime_error("push_reply size out of range");
		}
		Message replyToSave(pushReplyCall->reply_size, 0);

		// extract the reply-push synchronization pipe
		auto pipeDesc = requestMessage.extractDescriptorAtIndex(requestMessage.descriptors().size() - 1);
		char tmp = 1;

		if (pipeDesc < 0) {
			throw std::runtime_error("Failed to extract reply-push synchronization pipe");
		}

		if (!process->readMemory(pushReplyCall->reply, replyToSave.data().data(), pushReplyCall->reply_size)) {
			// lab 3 v80 D179: the client pushed a reply and then exited (or unmapped it) before we read it. That is the client's
			// problem, not the device's: throwing here terminated darlingserver ("terminate called ... Failed to read
			// client-pushed reply body"; MEASURED lab 3 v80, CompatProbe at cloudkit.account-status), and every process of the
			// device then trapped on its next RPC (psynch_mutexwait failed internally: -111). The push is dropped and the
			// client's synchronization pipe is released (a live client continues; a dead one never reads it), as D172 does for a
			// peer's ECONNRESET. DARLINGSERVER_PUSH_REPLY_DROP=0 = terminate as before.
			static int dropEnabled = -1;
			if (dropEnabled < 0) {
				const char* e = getenv("DARLINGSERVER_PUSH_REPLY_DROP");
				dropEnabled = !(e && e[0] == '0');
			}
			if (!dropEnabled) {
				throw std::runtime_error("Failed to read client-pushed reply body");
			}
			static unsigned d179Dropped;
			unsigned n = ++d179Dropped;
			if (n <= 4 || !(n & (n - 1))) {
				dprintf(2, "darlingserver: d179-pushed-reply-unreadable tid=%d size=%llu n=%u\n", (int)thread->id(), (unsigned long long)pushReplyCall->reply_size, n);
			}
			// lab 3 v82 (D187, review 4.35 F14): the server no longer holds the interrupted call's reply. A client that is still
			// alive leaves its interrupt and waits for that reply: it would wait forever. It gets an error reply for that call
			// instead (header only: the generated client returns its communication-error status on the short reply)
			{
				std::unique_lock lock(thread->_rwlock);
				if (!thread->_interrupts.empty() && !thread->_interrupts.top().savedReply && thread->_interrupts.top().interruptedCall) {
					auto failure = thread->_interrupts.top().interruptedCall->lab3FailureReply(-EFAULT);
					failure.data().resize(sizeof(dserver_rpc_replyhdr_t));
					failure.setAddress(requestMessage.address());
					thread->_interrupts.top().savedReply = std::move(failure);
					dprintf(2, "darlingserver: d187-lost-reply-error tid=%d call=%s\n", (int)thread->id(), Call::callNumberToString(thread->_interrupts.top().interruptedCall->number()));
				}
			}
			write(pipeDesc, &tmp, sizeof(tmp));
			close(pipeDesc);
			return nullptr;
		}

		replyToSave.replaceDescriptors(requestMessage.descriptors());
		requestMessage.replaceDescriptors({});

		replyToSave.setAddress(requestMessage.address());

		{
			std::unique_lock lock(thread->_rwlock);
			if ((thread->_pendingCall && thread->_pendingCall->number() == Call::Number::InterruptEnter) || thread->_lab3InterruptQueuedLocked()) {
				// lab 3 0228: or the interrupt_enter is queued (held during the active call's S2C copyout, or behind a pending
				// call) and doneWorking has not scheduled it yet: the pushed reply belongs to the call it interrupts
				dprintf(2, "darlingserver: lab3-0228 pushed-reply-kept-pending tid=%d\n", (int)thread->id());
				// this means the client got interrupted after we had already sent a reply for the interrupted call,
				// the client saw this unexpected reply while waiting for interrupt_enter to respond and sent it back to us,
				// and we received both calls (interrupt_enter and push_reply) at the same time
				thread->_pendingSavedReply = std::move(replyToSave);
			} else {
				if (thread->_interrupts.empty()) {
					// lab 3 0220: no interrupted call for this reply to belong to; drop it (the client's current call gets
					// its own reply) instead of terminating the server
					callLog.warning() << *thread << ": dropped a client-pushed reply (number " << lab3ReplyNumber(replyToSave) << ") outside of any interrupt (lab 3 0220)" << callLog.endLog;
					dprintf(2, "darlingserver: lab3-0228 pushed-reply-dropped tid=%d number=%d\n", (int)thread->id(), (int)lab3ReplyNumber(replyToSave));   // lab 3 0228: visible
				} else if (thread->_interrupts.top().savedReply) {
					auto& frame = thread->_interrupts.top();
					bool newMatches = lab3ReplyMatchesCall(replyToSave, frame.interruptedCall);
					bool oldMatches = lab3ReplyMatchesCall(*frame.savedReply, frame.interruptedCall);
					callLog.warning() << *thread << ": client-pushed reply (number " << lab3ReplyNumber(replyToSave) << ") collides with the saved reply (number " << lab3ReplyNumber(*frame.savedReply) << "); keeping the " << ((newMatches && !oldMatches) ? "pushed" : "saved") << " one (lab 3 0220)" << callLog.endLog;
					if (newMatches && !oldMatches) {
						frame.savedReply = std::move(replyToSave);
					}
				} else {
					thread->_interrupts.top().savedReply = std::move(replyToSave);
				}
			}
		}

		callLog.debug() << *thread << ": Saved client-pushed reply (" << ((thread->_pendingSavedReply) ? "pending" : "normal") << ")" << callLog.endLog;

		// write a byte to the pipe so the caller can continue
		write(pipeDesc, &tmp, sizeof(tmp));
		// and close it
		close(pipeDesc);

		return nullptr;
	}

	// finally, let's construct the call class

	#define CALL_CASE(_callName, _className) \
		case dserver_callnum_ ## _callName: { \
			if (requestMessage.data().size() < sizeof(dserver_rpc_call_ ## _callName ## _t)) { \
				throw std::invalid_argument("Message buffer was too small for dserver_call_" #_callName "_t"); \
			} \
			result = std::make_shared<_className>(thread, reinterpret_cast<dserver_rpc_call_ ## _callName ## _t*>(header), std::move(requestMessage)); \
		} break;

	switch (header->number) {
		DSERVER_CONSTRUCT_CASES

		default:
			throw std::invalid_argument("Invalid call number");
	}

	#undef CALL_CASE

	if (thread) {
		if (!thread->setPendingCall(result)) {
			return nullptr;   // lab 3 0228: interrupt_enter held during an S2C copyout; scheduling now would resume the waiting call
		}
		return result;
	} else {
		Thread::kernelAsync([result]() {
			result->processCall();
		});
		return nullptr;
	}
};

DarlingServer::Call::Call(std::shared_ptr<Thread> thread, Address replyAddress, dserver_rpc_callhdr_t* callHeader):
	_thread(thread),
	_replyAddress(replyAddress),
	_header(*callHeader)
	{};

DarlingServer::Call::~Call() {};

std::shared_ptr<DarlingServer::Thread> DarlingServer::Call::thread() const {
	return _thread.lock();
};

DarlingServer::Message DarlingServer::Call::lab3FailureReply(int code) const {
	// 1 KiB: at least every reply struct (all start with dserver_rpc_replyhdr_t); a longer datagram is truncated by the
	// client's recvmsg, and the generated client checks only the header
	Message reply(1024, 0);
	memset(reply.data().data(), 0, reply.data().size());
	reply.setAddress(_replyAddress);
	auto header = reinterpret_cast<dserver_rpc_replyhdr_t*>(reply.data().data());
	header->number = _header.number;
	header->code = code;
	return reply;
};

void DarlingServer::Call::sendBasicReply(int resultCode) {
	throw std::runtime_error("This call cannot send a basic reply");
};

void DarlingServer::Call::sendBSDReply(int resultCode, uint32_t returnValue) {
	throw std::runtime_error("This call cannot send a BSD reply");
};

bool DarlingServer::Call::isXNUTrap() const {
	return false;
};

bool DarlingServer::Call::isBSDTrap() const {
	return false;
};

void DarlingServer::Call::sendReply(Message&& reply) {
	Server::sharedInstance().sendMessage(std::move(reply));
};

//
// call processing
//

/*
 *
 * A note about RPC wrappers:
 *
 * The auto-generated RPC wrappers provide both client-side wrappers as well as server-side wrappers.
 * The server-side wrappers automatically handle a few things like replies and descriptors.
 *
 * Replies:
 * The RPC wrappers provide a custom `_sendReply` method specific to each call class.
 * This method takes the result/status code as its first parameter followed by the return parameters
 * specified in the call interface. When a call is done processing, it simply calls `_sendReply` with the necessary
 * parameters and the RPC wrappers will take care of setting up the message and loading it onto the reply queue
 * for the server to send it out.
 *
 * Descriptors:
 * The RPC wrappers automatically handle ownership of descriptors, both incoming and outgoing.
 *
 * Incoming descriptors are extracted from the message and ownership is moved into the call instance.
 * The call processing code can use the descriptor however it likes while the call instance is still alive.
 * If it would like to move ownership out of the call instance, it can set the descriptor in the `_body` to `-1`.
 * Descriptors still left in the `_body` when the call instance is destroyed are automatically closed.
 *
 * Ownership of outgoing descriptors is passed into the reply message. In other words, when a descriptor
 * is given to `_sendReply`, the call instance loses ownership of that descriptor. If the call instance
 * would like to retain ownership, it should `dup()` the descriptor and pass the `dup()`ed descriptor to `_sendReply` instead.
 *
 */

void DarlingServer::Call::Checkin::processCall() {
	// the Call instance creation already took care of registering the process and thread.

	int code = 0;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			// the process needs to know when the checkin occurs, in case it has a pending replacement
			// and also to notify its parent about when the fork is complete
			process->notifyCheckin(static_cast<Process::Architecture>(_header.architecture));
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::S2CHelperRegister::processCall() {
	int code = -ESRCH;
	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			process->registerS2CHelperThread(thread);
			code = 0;
		}
	}
	_sendReply(code);
};

/* lab 4 L4-D03: fileports */
void DarlingServer::Call::FileportMakeport::processCall() {
	int code = 0;
	uint32_t port = 0;
	if (_body.fd < 0) {
		code = -EBADF;
	} else {
		int fd = _body.fd;
		_body.fd = -1; // the fileport owns it now (also on failure: dtape closes it)
		port = dtape_fileport_makeport(fd);
		if (port == 0) {
			code = -ENOMEM;
		}
	}
	_sendReply(code, port);
};

/* Darling D210 (lab 2 t71): see dtape_memory_shanon_register (duct-tape memory.c). */
void DarlingServer::Call::ShanonRegister::processCall() {
	int code = -ESRCH;
	int fd = _body.fd;
	_body.fd = -1; // dtape owns it now (also on failure: it is closed)
	if (fd < 0) {
		code = -EBADF;
	} else if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			code = dtape_memory_shanon_register(process->_dtapeTask, _body.address, _body.size, _body.offset, fd);
			fd = -1;
		}
	}
	if (fd >= 0) {
		close(fd);
	}
	_sendReply(code);
};

/* Darling D211 (lab 2 t71): see dtape_memory_shanon_fd (duct-tape memory.c). */
void DarlingServer::Call::ShanonFd::processCall() {
	int code = -ESRCH;
	int fd = -1;
	uint64_t offset = 0;
	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			code = dtape_memory_shanon_fd(process->_dtapeTask, _body.address, _body.size, &offset, &fd);
		}
	}
	_sendReply(code, offset, fd); // the reply message owns fd (closed after it is sent)
};

void DarlingServer::Call::FileportMakefd::processCall() {
	int code = 0;
	int fd = -1;
	int held = dtape_fileport_fd(_body.port);
	if (held < 0) {
		code = -EINVAL;
	} else if ((fd = dup(held)) < 0) {
		code = -errno;
	}
	_sendReply(code, fd); // the reply message owns fd (closed after it is sent)
};

void DarlingServer::Call::Checkout::processCall() {
	int code = 0;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			if (_body.exec_listener_pipe >= 0) {
				// this is actually an execve;
				// let's monitor the FD we got

				// make it non-blocking
				int flags = fcntl(_body.exec_listener_pipe, F_GETFL);
				if (flags < 0) {
					code = -errno;
				} else {
					flags |= O_NONBLOCK;
					if (fcntl(_body.exec_listener_pipe, F_SETFL, flags) < 0) {
						code = -errno;
					} else {
						// now monitor it
						auto fd = std::make_shared<FD>(_body.exec_listener_pipe);
						_body.exec_listener_pipe = -1; // the FD instance now owns the descriptor

						auto replacingWithDarlingProcess = _body.executing_macho;

						std::weak_ptr<Process> weakProcess = process;
						Server::sharedInstance().addMonitor(std::make_shared<Monitor>(fd, Monitor::Event::HangUp, false, true, [fd, weakProcess, replacingWithDarlingProcess](std::shared_ptr<Monitor> monitor, Monitor::Event events) {
							Server::sharedInstance().removeMonitor(monitor);

							auto process = weakProcess.lock();

							if (!process) {
								// the process died...
								return;
							}

							char tmp;
							int result = read(fd->fd(), &tmp, sizeof(tmp));

							if (result < 0) {
								// we shouldn't even get EAGAIN
								throw std::system_error(errno, std::generic_category(), "Failed to read from exec listener pipe");
							}

							if (result == 0) {
								// the execve succeeded
								if (replacingWithDarlingProcess) {
									process->setPendingReplacement();
								} else {
									// the Darling process was replaced with a non-Darling process
									// treat it like death
									process->notifyDead();
								}
							} else {
								// the execve failed
								// do nothing in this case
							}
						}));
					}
				}
			} else {
				thread->notifyDead();

				// if this was the last thread in the process, it'll be automatically unregistered
			}
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	// clear the thread pointer so that the reply will be sent directly through the server
	// (otherwise, we would attempt to send it through the thread, which is now dead)
	_thread.reset();

	_sendReply(code);
};

void DarlingServer::Call::VchrootPath::processCall() {
	int code = 0;
	size_t fullLength = 0;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			if (_body.buffer_size > 0) {
				auto tmpstr = process->vchrootPath().substr(0, _body.buffer_size - 1);
				auto len = std::min(tmpstr.length() + 1, _body.buffer_size);

				fullLength = process->vchrootPath().length();

				if (!process->writeMemory(_body.buffer, tmpstr.c_str(), len, &code)) {
					// writeMemory returns a positive error code, but we want a negative one
					code = -code;
				}
			}
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, fullLength);
};

void DarlingServer::Call::TaskSelfTrap::processCall() {
	const auto taskSelfPort = dtape_task_self_trap();
	_sendReply(0, taskSelfPort);
};

void DarlingServer::Call::HostSelfTrap::processCall() {
	const auto hostSelfPort = dtape_host_self_trap();
	_sendReply(0, hostSelfPort);
};

void DarlingServer::Call::ThreadSelfTrap::processCall() {
	const auto threadSelfPort = dtape_thread_self_trap();
	_sendReply(0, threadSelfPort);
};

void DarlingServer::Call::MachReplyPort::processCall() {
	const auto machReplyPort = dtape_mach_reply_port();
	_sendReply(0, machReplyPort);
};

void DarlingServer::Call::Kprintf::processCall() {
	static auto kprintfLog = Log("kprintf");
	int code = 0;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			char* tmp = (char*)malloc(_body.string_length + 1);

			if (tmp) {
				if (process->readMemory(_body.string, tmp, _body.string_length, &code)) {
					size_t len = _body.string_length;

					// strip trailing whitespace
					while (len > 0 && isspace(tmp[len - 1])) {
						--len;
					}
					tmp[len] = '\0';

					kprintfLog.info() << tmp << kprintfLog.endLog;
				} else {
					// readMemory returns a positive error code, but we want a negative one
					code = -code;
				}

				free(tmp);
			} else {
				code = -ENOMEM;
			}
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::StartedSuspended::processCall() {
	int code = 0;
	bool suspended = false;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			suspended = process->startSuspended();
			process->setStartSuspended(false);
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, suspended);
};

void DarlingServer::Call::GetTracer::processCall() {
	int code = 0;
	int32_t tracer = 0;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			if (auto tracerProcess = process->tracerProcess()) {
				tracer = tracerProcess->nsid();
			} else {
				// leave `tracer` as 0
			}
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, tracer);
};

void DarlingServer::Call::Uidgid::processCall() {
	int code = 0;
	int uid = -1;
	int gid = -1;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			// HACK
			// we shouldn't need to access _dtapeTask; Process should provide a method for this (but it doesn't yet because i'm not sure how to make that API feel at-home in C++)
			dtape_task_uidgid(process->_dtapeTask, _body.new_uid, _body.new_gid, &uid, &gid);
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, uid, gid);
};

void DarlingServer::Call::SetThreadHandles::processCall() {
	int code = 0;

	if (auto thread = _thread.lock()) {
		thread->setThreadHandles(_body.pthread_handle, _body.dispatch_qaddr);
	} else {
		code = -ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::Vchroot::processCall() {
	int code = 0;

	// TODO: wrap all `processCall` calls in try-catch like this
	try {
		if (auto thread = _thread.lock()) {
			if (auto process = thread->process()) {
				process->setVchrootDirectory(std::make_shared<FD>(_body.directory_fd));
				_body.directory_fd = -1;
			} else {
				code = -ESRCH;
			}
		} else {
			code = -ESRCH;
		}
	} catch (std::system_error err) {
		code = -err.code().value();
	} catch (...) {
		code = std::numeric_limits<int>::min();
	}

	_sendReply(code);
};

void DarlingServer::Call::MldrPath::processCall() {
	int code = 0;
	uint64_t fullLength = 0;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			auto tmpstr = std::string(Config::defaultMldrPath).substr(0, _body.buffer_size - 1);
			auto len = std::min(tmpstr.length() + 1, _body.buffer_size);

			fullLength = process->vchrootPath().length();

			if (!process->writeMemory(_body.buffer, tmpstr.c_str(), len, &code)) {
				// writeMemory returns a positive error code, but we want a negative one
				code = -code;
			}
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, fullLength);
};

void DarlingServer::Call::ThreadGetSpecialReplyPort::processCall() {
	_sendReply(0, dtape_thread_get_special_reply_port());
};

// Darling D180 (lab 3 v81): Mach eventlink traps, run on the calling thread's microthread like the semaphore traps
void DarlingServer::Call::MachEventlinkSignal::processCall() {
	_sendReply(0, dtape_mach_eventlink_signal(_body.eventlink_port, _body.signal_count));
};

void DarlingServer::Call::MachEventlinkWaitUntil::processCall() {
	_sendReply(0, dtape_mach_eventlink_wait_until(_body.eventlink_port, _body.wait_count, _body.deadline, _body.clock_id, _body.option));
};

void DarlingServer::Call::MachEventlinkSignalWaitUntil::processCall() {
	_sendReply(0, dtape_mach_eventlink_signal_wait_until(_body.eventlink_port, _body.wait_count, _body.signal_count, _body.deadline, _body.clock_id, _body.option));
};

void DarlingServer::Call::MkTimerCreate::processCall() {
	_sendReply(0, dtape_mk_timer_create());
};

void DarlingServer::Call::PthreadKill::processCall() {
	int code = 0;

	if (auto targetThread = Thread::threadForPort(_body.thread_port)) {
		try {
			targetThread->sendSignal(_body.signal);
		} catch (std::system_error e) {
			code = -e.code().value();
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::PthreadCanceled::processCall() {
	int code = 0;

	callLog.warning() << "TODO: " << __PRETTY_FUNCTION__ << callLog.endLog;
	code = -ENOSYS;

	_sendReply(code);
};

void DarlingServer::Call::PthreadMarkcancel::processCall() {
	int code = 0;

	if (auto targetThread = Thread::threadForPort(_body.thread_port)) {
		callLog.warning() << "TODO: " << __PRETTY_FUNCTION__ << callLog.endLog;
		code = -ENOSYS;
	} else {
		code = -ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::KqchanMachPortOpen::processCall() {
	int code = 0;
	int socket = -1;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			auto kqchan = std::make_shared<Kqchan::MachPort>(process, _body.port_name, _body.receive_buffer, _body.receive_buffer_size, _body.saved_filter_flags);

			try {
				socket = kqchan->setup();
			} catch (std::system_error e) {
				code = -e.code().value();
			} catch (...) {
				// just report that we couldn't find the port
				code = -ESRCH;
			}

			process->registerKqchan(kqchan);
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, socket);
};

void DarlingServer::Call::KqchanProcOpen::processCall() {
	int code = 0;
	int socket = -1;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			auto kqchan = std::make_shared<Kqchan::Process>(process, _body.pid, _body.flags);

			try {
				socket = kqchan->setup();
			} catch (std::system_error e) {
				code = -e.code().value();
			} catch (...) {
				// just report that we couldn't find the process
				code = -ESRCH;
			}

			process->registerKqchan(kqchan);
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, socket);
};

void DarlingServer::Call::ForkWaitForChild::processCall() {
	int code = 0;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			process->waitForChildAfterFork();
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::Sigprocess::processCall() {
	int code = 0;
	int newBSDSignal = 0;

	if (auto thread = _thread.lock()) {
		try {
			thread->processSignal(_body.bsd_signal_number, _body.linux_signal_number, _body.code, _body.signal_address, _body.thread_state, _body.float_state);
			newBSDSignal = thread->pendingSignal();
		} catch (std::system_error e) {
			code = -e.code().value();
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, newBSDSignal);
};

void DarlingServer::Call::TaskIs64Bit::processCall() {
	int code = 0;
	bool is64Bit = false;

	if (auto maybeTargetProcess = processRegistry().lookupEntryByNSID(_body.id)) {
		auto targetProcess = *maybeTargetProcess;
		is64Bit = targetProcess->is64Bit();
	} else {
		code = -ESRCH;
	}

	_sendReply(code, is64Bit);
};

void DarlingServer::Call::InterruptEnter::processCall() {
	Thread::_handleInterruptEnterForCurrentThread();

	_sendReply(0);
};

void DarlingServer::Call::InterruptExit::processCall() {
	auto thread = _thread.lock();

	dtape_thread_sigexc_exit(thread->_dtapeThread);

	_sendReply(0);

	{
		std::unique_lock lock(thread->_rwlock);

		auto tmp = std::move(thread->_interrupts.top());

		thread->_interrupts.pop();

		if (tmp.savedReply) {
			callLog.debug() << *thread << ": Going to send saved reply" << callLog.endLog;
			Server::sharedInstance().sendMessage(std::move(*tmp.savedReply));
			tmp.savedReply = std::nullopt;
		}
	}
};

void DarlingServer::Call::ConsoleOpen::processCall() {
	static Log consoleLog("console");

	int code = 0;
	int sockets[2] = { -1, -1 };

	// we don't really need bidirectional communication, so a pipe would suffice,
	// except that when you set O_NONBLOCK on one side of a pipe, it is set for both.

	if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sockets) < 0) {
		int err = errno;
		callLog.warning() << __PRETTY_FUNCTION__ << ": socketpair failed with " << err << callLog.endLog;

		// just report EMFILE for the peer
		code = EMFILE;
	} else {
		// make our side non-blocking
		int flags = fcntl(sockets[0], F_GETFL);
		if (flags < 0) {
			code = -errno;
		} else {
			flags |= O_NONBLOCK;
			if (fcntl(sockets[0], F_SETFL, flags) < 0) {
				code = -errno;
			} else {
				// now monitor it
				auto fd = std::make_shared<FD>(sockets[0]);
				std::weak_ptr<Process> weakProcess;

				if (auto thread = _thread.lock()) {
					if (auto process = thread->process()) {
						weakProcess = process;
					}
				}

				Server::sharedInstance().addMonitor(std::make_shared<Monitor>(fd, Monitor::Event::Readable | Monitor::Event::HangUp, false, false, [fd, weakProcess](std::shared_ptr<Monitor> monitor, Monitor::Event events) {
					auto proc = weakProcess.lock();

					if (!proc || static_cast<uint64_t>(events & Monitor::Event::HangUp) != 0) {
						Server::sharedInstance().removeMonitor(monitor);
						return;
					}

					if (static_cast<uint64_t>(events & Monitor::Event::Readable) != 0) {
						std::stringstream data;
						while (true) {
							char buf[128];
							auto count = read(fd->fd(), buf, sizeof(buf) - 1);
							if (count <= 0) {
								break;
							}
							buf[count] = '\0';
							data << buf;
						}
						consoleLog.info() << *proc << ": " << data.rdbuf();
					}
				}));
			}
		}
	}

	if (code != 0) {
		if (sockets[0] >= 0) {
			close(sockets[0]);
			sockets[0] = -1;
		}
		if (sockets[1] >= 0) {
			close(sockets[1]);
			sockets[1] = -1;
		}
	}
	_sendReply(code, sockets[1]);
};

void DarlingServer::Call::SetDyldInfo::processCall() {
	int code = 0;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			dtape_task_set_dyld_info(process->_dtapeTask, _body.address, _body.length);
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::StopAfterExec::processCall() {
	int code = 0;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			process->setStartSuspended(true);
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::SetTracer::processCall() {
	int code = 0;
	std::shared_ptr<Process> targetProcess = nullptr;
	std::shared_ptr<Process> tracerProcess = nullptr;

	if (_body.target == 0) {
		if (auto thread = _thread.lock()) {
			targetProcess = thread->process();
		}
	} else {
		if (auto maybeTargetProcess = processRegistry().lookupEntryByNSID(_body.target)) {
			targetProcess = *maybeTargetProcess;
		}
	}

	if (targetProcess) {
		if (_body.tracer == 0) {
			// leave tracer process as nullptr
		} else {
			if (auto maybeTracerProcess = processRegistry().lookupEntryByNSID(_body.tracer)) {
				tracerProcess = *maybeTracerProcess;
			} else {
				// intentionally not negated because this is not an internal error;
				// this is a perfectly valid case
				code = ESRCH;
			}
		}

		if (code == 0) {
			if (!targetProcess->setTracerProcess(tracerProcess)) {
				// again, not negated because this isn't an internal error;
				// simply indicates there was already a tracer set for the target
				code = EPERM;
			}
		}
	} else {
		// ditto from before
		code = ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::TidForThread::processCall() {
	int code = 0;
	int32_t tid = 0;

	if (auto thread = Thread::threadForPort(_body.thread)) {
		tid = thread->nsid();
	} else {
		// might be user error (e.g. invalid port number or dead thread), so don't negate it
		code = ESRCH;
	}

	_sendReply(code, tid);
};

void DarlingServer::Call::PtraceSigexc::processCall() {
	int code = 0;

	if (auto maybeProcess = processRegistry().lookupEntryByNSID(_body.target)) {
		auto process = *maybeProcess;

		dtape_task_set_sigexc_enabled(process->_dtapeTask, _body.enabled);
		dtape_task_try_resume(process->_dtapeTask);
	} else {
		// not negated because this isn't an internal error
		code = ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::PtraceThupdate::processCall() {
	int code = 0;

	if (auto maybeThread = threadRegistry().lookupEntryByNSID(_body.target)) {
		auto thread = *maybeThread;

		thread->setPendingSignal(_body.signum);
	} else {
		// not negated because this isn't an internal error
		code = ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::ThreadSuspended::processCall() {
	int code = 0;

	if (auto thread = _thread.lock()) {
		code = thread->waitWhileUserSuspended(_body.thread_state, _body.float_state);   // lab 3 v46 L3-0267
	} else {
		code = -ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::S2CPerform::processCall() {
	int code = 0;

	if (auto thread = _thread.lock()) {
		dtape_semaphore_up(thread->_s2cInterruptEnterSemaphore);
		dtape_semaphore_down_simple(thread->_s2cInterruptExitSemaphore);
	} else {
		code = -ESRCH;
	}

	_sendReply(code);
};

void DarlingServer::Call::SetExecutablePath::processCall() {
	int code = 0;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			std::string tmpstr;
			tmpstr.resize(_body.buffer_size);
			if (!process->readMemory((uintptr_t)_body.buffer, tmpstr.data(), _body.buffer_size, &code)) {
				code = -code;
			} else {
				process->setExecutablePath(tmpstr.c_str());
			}
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code);
}

void DarlingServer::Call::GetExecutablePath::processCall() {
	int code = 0;
	uint64_t fullLength;

	if (auto callingThread = _thread.lock()) {
		if (auto callingProcess = callingThread->process()) {
			if (auto maybeTargetProcess = processRegistry().lookupEntryByNSID(_body.pid)) {
				auto targetProcess = *maybeTargetProcess;
				auto path = targetProcess->executablePath();
				auto len = std::min(path.length() + 1, _body.buffer_size);
				if (!callingProcess->writeMemory((uintptr_t)_body.buffer, path.c_str(), len, &code)) {
					code = -code;
				}
				fullLength = path.length();
			} else {
				// not negated because this is an acceptable case.
				// e.g. the target process may have died before the call was processed.
				code = ESRCH;
			}
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, fullLength);
}

void DarlingServer::Call::Groups::processCall() {
	int code = 0;
	std::vector<uint32_t> oldGroups;

	if (auto thread = _thread.lock()) {
		if (auto process = thread->process()) {
			oldGroups = process->groups();

			if (_body.new_groups != 0 && _body.new_group_count > 0) {
				std::vector<uint32_t> newGroups;
				newGroups.resize(_body.new_group_count);

				if (!process->readMemory((uintptr_t)_body.new_groups, newGroups.data(), newGroups.size() * sizeof(uint32_t), &code)) {
					code = -code;
				} else {
					process->setGroups(newGroups);
				}
			}

			if (code == 0 && _body.old_groups != 0 && _body.old_group_space > 0) {
				auto len = std::min(oldGroups.size(), _body.old_group_space) * sizeof(uint32_t);
				if (!process->writeMemory((uintptr_t)_body.old_groups, oldGroups.data(), len, &code)) {
					code = -code;
				}
			}
		} else {
			code = -ESRCH;
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, oldGroups.size());
};

void DarlingServer::Call::DebugListProcesses::processCall() {
	int code = 0;
	auto processes = processRegistry().copyEntries();
	int pipes[2] = {-1, -1};

	code = pipe(pipes);
	if (code == 0) {
		for (const auto& process: processes) {
			dserver_debug_process_t debugProcess;
			debugProcess.pid = process->nsid();
			debugProcess.port_count = dtape_debug_task_port_count(process->_dtapeTask);
			write(pipes[1], &debugProcess, sizeof(debugProcess));
		}

		close(pipes[1]);
	}

	_sendReply(code, processes.size(), pipes[0]);
};

void DarlingServer::Call::DebugListPorts::processCall() {
	int code = 0;
	uint64_t portCount = 0;
	int pipes[2] = {-1, -1};

	if (auto maybeProcess = processRegistry().lookupEntryByNSID(_body.process)) {
		auto process = *maybeProcess;

		code = pipe(pipes);
		if (code == 0) {
			portCount = dtape_debug_task_list_ports(process->_dtapeTask, [](void* context, const dtape_debug_port_t* port) {
				int& writeFD = *(int*)context;
				dserver_debug_port_t debugPort;

				debugPort.port_name = port->name;
				debugPort.rights = port->rights;
				debugPort.refs = port->refs;
				debugPort.messages = port->messages;

				write(writeFD, &debugPort, sizeof(debugPort));

				return true;
			}, &pipes[1]);
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, portCount, pipes[0]);
};

void DarlingServer::Call::DebugListMembers::processCall() {
	int code = 0;
	uint64_t portCount = 0;
	int pipes[2] = {-1, -1};

	if (auto maybeProcess = processRegistry().lookupEntryByNSID(_body.process)) {
		auto process = *maybeProcess;

		code = pipe(pipes);
		if (code == 0) {
			portCount = dtape_debug_portset_list_members(process->_dtapeTask, _body.portset, [](void* context, const dtape_debug_port_t* port) {
				int& writeFD = *(int*)context;
				dserver_debug_port_t debugPort;

				debugPort.port_name = port->name;
				debugPort.rights = port->rights;
				debugPort.refs = port->refs;
				debugPort.messages = port->messages;

				write(writeFD, &debugPort, sizeof(debugPort));

				return true;
			}, &pipes[1]);
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, portCount, pipes[0]);
};

void DarlingServer::Call::DebugListMessages::processCall() {
	int code = 0;
	uint64_t portCount = 0;
	int pipes[2] = {-1, -1};

	if (auto maybeProcess = processRegistry().lookupEntryByNSID(_body.process)) {
		auto process = *maybeProcess;

		code = pipe(pipes);
		if (code == 0) {
			portCount = dtape_debug_port_list_messages(process->_dtapeTask, _body.port, [](void* context, const dtape_debug_message_t* port) {
				int& writeFD = *(int*)context;
				dserver_debug_message_t debugMessage;

				debugMessage.sender = port->sender;
				debugMessage.size = port->size;

				write(writeFD, &debugMessage, sizeof(debugMessage));

				return true;
			}, &pipes[1]);
		}
	} else {
		code = -ESRCH;
	}

	_sendReply(code, portCount, pipes[0]);
};

DSERVER_CLASS_SOURCE_DEFS;

/* Read the genuine executable's LC_UUID. Identity itself comes from the
 * server registry, not from a truncated PID or a virtual /proc pathname. */
static bool process_identity_uuid(const std::string& path, uint64_t& low, uint64_t& high) {
    std::ifstream file(path, std::ios::binary);
    /* lab 3 verdict23 (0170): a universal (fat) executable, such as Xcode's xctest agent, is read at its arm64 slice.
     * Before, it failed with ENOEXEC, proc_pidinfo(PROC_PIDUNIQIDENTIFIERINFO) failed, and libdispatch trapped in
     * _firehose_task_buffer_init ("Unable to get the unique pid") at the first os_log/signpost use. */
    uint32_t fat_magic = 0;
    if (!file.read(reinterpret_cast<char*>(&fat_magic), 4)) return false;
    uint64_t slice = 0;
    if (fat_magic == 0xbebafeca || fat_magic == 0xbfbafeca) {   /* FAT_MAGIC / FAT_MAGIC_64, big-endian on disk */
        const bool fat64 = fat_magic == 0xbfbafeca;
        uint32_t nfat = 0;
        if (!file.read(reinterpret_cast<char*>(&nfat), 4)) return false;
        nfat = __builtin_bswap32(nfat);
        if (nfat == 0 || nfat > 64) return false;
        bool picked = false;
        for (uint32_t i = 0; i < nfat && !picked; i++) {
            uint32_t arch[8] = {0};   /* fat_arch: 5 x u32; fat_arch_64: cputype, cpusubtype, u64 offset, u64 size, align, reserved */
            if (!file.read(reinterpret_cast<char*>(arch), fat64 ? 32 : 20)) return false;
            if (__builtin_bswap32(arch[0]) != 0x0100000c) continue;   /* CPU_TYPE_ARM64 */
            slice = fat64 ? ((uint64_t)__builtin_bswap32(arch[2]) << 32 | __builtin_bswap32(arch[3])) : __builtin_bswap32(arch[2]);
            picked = true;
        }
        if (!picked) return false;
    }
    if (!file.seekg(static_cast<std::streamoff>(slice))) return false;
    uint32_t header[8];
    if (!file.read(reinterpret_cast<char*>(header), sizeof(header)) ||
        header[0]!=0xfeedfacf || header[3]!=2 || header[4]>4096 || header[5]>1048576) return false;
    std::vector<unsigned char> commands(header[5]);
    if (!file.read(reinterpret_cast<char*>(commands.data()), commands.size())) return false;
    size_t offset=0;bool found=false;low=0;high=0;
    for (uint32_t i=0;i<header[4];i++) {
        if (offset+8>commands.size()) return false;
        uint32_t cmd,size;std::memcpy(&cmd,commands.data()+offset,4);std::memcpy(&size,commands.data()+offset+4,4);
        if (size<8 || size%8 || size>commands.size()-offset) return false;
        if (cmd==0x1b) {
            if (found || size!=24) return false;
            std::memcpy(&low,commands.data()+offset+8,8);
            std::memcpy(&high,commands.data()+offset+16,8);found=true;
        }
        offset+=size;
    }
    return offset==commands.size(); /* A valid image can genuinely omit LC_UUID. */
}
void DarlingServer::Call::ProcIdentitySelf::processCall() {
    int code=-ESRCH;uint64_t uniqueid=0,parent_uniqueid=0,uuid_low=0,uuid_high=0;uint32_t generation=0;
    if (auto thread=_thread.lock()) {
        if (auto process=thread->process()) {
            if (auto target=processRegistry().lookupEntryByNSID(_body.pid)) {
                if (*target!=process) code=-ENOTSUP; /* No new foreign-process policy. */
                else if (!process_identity_uuid(process->executablePath(),uuid_low,uuid_high)) code=-ENOEXEC;
                else {
                    /* Registration already rejects generation overflow before publication. */
                    uniqueid=process->eternalID()+1;generation=static_cast<uint32_t>(uniqueid);
                    if (auto parent=process->parentProcess()) parent_uniqueid=parent->eternalID()+1;
                    code=0;
                }
            }
        }
    }
    _sendReply(code,uniqueid,parent_uniqueid,generation,uuid_low,uuid_high);
}

/* lab 3 v85 D195: the identity of the memory behind a process-shared pthread object (duct-tape psynch.c vm_map_page_info).
 * XNU keys process-shared mutexes, condition variables and rwlocks by (VM object, offset) so that every process mapping
 * the same memory finds the same wait queue. darlingserver gave libpthread's kernel side no vm_map_page_info callback:
 * the first contended process-shared object called a NULL pointer and the server died with SIGSEGV, taking every device
 * with it (MEASURED lab 3 v85: ps85 phase G, 3/3). Here a shared mapping ('s' in /proc/PID/maps: MAP_SHARED anonymous
 * memory is a shmem inode, a file mapping its file) is identified by device:inode and the offset in it, the same in
 * every process; a private mapping gets a key that only this process can produce (it can share with nobody anyway). */
extern "C" int dserver_lab3_shared_identity(int pid, uint64_t addr, uint64_t* object, uint64_t* offset)
{
	char path[64];
	snprintf(path, sizeof(path), "/proc/%d/maps", pid);
	FILE* f = fopen(path, "re");
	if (!f)
		return -1;
	char line[640];
	int rc = -1;
	while (fgets(line, sizeof(line), f)) {
		unsigned long long s, e, off, ino;
		unsigned int maj, min;
		char perms[8];
		if (sscanf(line, "%llx-%llx %7s %llx %x:%x %llu", &s, &e, perms, &off, &maj, &min, &ino) != 7)
			continue;
		if (addr < s || addr >= e)
			continue;
		if (perms[3] == 's' && ino != 0) {
			*object = ((uint64_t)maj << 52) ^ ((uint64_t)min << 40) ^ (uint64_t)ino;
			*offset = off + (addr - s);
		} else {
			*object = (1ull << 63) | ((uint64_t)(uint32_t)pid << 31) | ((s >> 12) & 0x7fffffffull);
			*offset = addr - s;
		}
		rc = 0;
		break;
	}
	fclose(f);
	return rc;
}
