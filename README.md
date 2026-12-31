# rideflow-memory
RideFlow answers questions about Bengaluru airport and city ride demand. The first time it sees a slice it computes the answer from 6,745 requests and saves it to Meko. The next time the same slice is asked, in any wording, it answers from Meko memory in one step with no table read. The demo shows the same question twice, side by side.
